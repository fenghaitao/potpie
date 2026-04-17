"""Wiki router — project-aware wiki API."""

from __future__ import annotations

import subprocess
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Dict, List, Optional

from fastapi import BackgroundTasks, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.modules.auth.auth_service import AuthService
from app.modules.projects.projects_model import Project
from app.modules.utils.APIRouter import APIRouter

router = APIRouter()

# Skill script paths
_APP_ROOT = Path(__file__).resolve().parents[3]
SKILL_SCRIPT = _APP_ROOT / ".github/skills/deepwiki-open-wiki/scripts/generate_deepwiki.py"
PYTHON_BIN = _APP_ROOT / ".venv/bin/python"

# In-memory job tracker (local dev — process restarts clear it, which is fine)
_jobs: Dict[str, dict] = {}


# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------

class WikiPage(BaseModel):
    title: str
    section: str
    slug: str
    path: str


class WikiContent(WikiPage):
    content: str


class RepoInfo(BaseModel):
    project_id: str
    repo_name: str
    branch_name: str
    status: str
    repo_path: Optional[str]
    wiki_exists: bool


class GenerateRequest(BaseModel):
    project_id: str


class JobStatus(BaseModel):
    job_id: str
    status: str   # running | done | error
    message: str


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _resolve_repo(repo_path: str) -> Path:
    """Resolve repo_path to a canonical absolute path (symlink-safe)."""
    return Path(repo_path).resolve()


def _wiki_content_root(repo_path: str) -> Path:
    """Return the deepwiki-open default output path for a repo."""
    return _resolve_repo(repo_path) / ".repowiki" / "en" / "content"


def _wiki_structure_xml(repo_path: str) -> Path:
    return _resolve_repo(repo_path) / ".repowiki" / "wiki_structure.xml"


def _slug_to_title(name: str) -> str:
    return name.replace("_", " ")


def _collect_pages_alphabetical(
    content_root: Path, *, exclude_keys: set | None = None,
) -> List[WikiPage]:
    """Collect all .md pages under content_root in alphabetical order."""
    exclude = exclude_keys or set()
    pages: List[WikiPage] = []
    for section_dir in sorted(content_root.iterdir()):
        if not section_dir.is_dir():
            continue
        section = _slug_to_title(section_dir.name)
        for md_file in sorted(section_dir.glob("*.md")):
            key = md_file.stem.replace("_", " ").lower()
            if key not in exclude:
                slug = f"{section_dir.name}/{md_file.stem}"
                pages.append(WikiPage(
                    title=_slug_to_title(md_file.stem),
                    section=section,
                    slug=slug,
                    path=str(md_file.relative_to(content_root)),
                ))
    return pages


def _pages_from_xml(xml_path: Path, content_root: Path) -> List[WikiPage]:
    """Parse wiki_structure.xml and return pages in XML-defined order.

    Any .md files not referenced in the XML are appended at the end.
    """
    # Build a lookup: normalised_title → (section_dir_name, md_path)
    all_files: Dict[str, tuple] = {}
    for section_dir in content_root.iterdir():
        if not section_dir.is_dir():
            continue
        for md_file in section_dir.glob("*.md"):
            key = md_file.stem.replace("_", " ").lower()
            all_files[key] = (section_dir.name, md_file)

    try:
        tree = ET.parse(xml_path)
        root = tree.getroot()
    except ET.ParseError:
        return _collect_pages_alphabetical(content_root)

    # Map page id → title
    page_map: Dict[str, str] = {}
    for page_el in root.findall("pages/page"):
        pid = page_el.get("id", "")
        title_el = page_el.find("title")
        if pid and title_el is not None and title_el.text:
            page_map[pid] = title_el.text.strip()

    # Map section id → section title
    section_title_map: Dict[str, str] = {}
    for sec_el in root.findall("sections/section"):
        sid = sec_el.get("id", "")
        t = sec_el.find("title")
        if sid and t is not None and t.text:
            section_title_map[sid] = t.text.strip()

    seen_keys: set = set()
    pages: List[WikiPage] = []

    for sec_el in root.findall("sections/section"):
        sid = sec_el.get("id", "")
        section_label = section_title_map.get(sid, "")

        for ref_el in sec_el.findall("pages/page_ref"):
            pid = ref_el.text and ref_el.text.strip()
            if not pid or pid not in page_map:
                continue
            page_title = page_map[pid]
            key = page_title.lower()
            match = all_files.get(key)
            if not match:
                continue
            section_dir_name, md_file = match
            slug = f"{section_dir_name}/{md_file.stem}"
            seen_keys.add(key)
            pages.append(WikiPage(
                title=page_title,
                section=section_label,
                slug=slug,
                path=str(md_file.relative_to(content_root)),
            ))

    # Append any files not covered by the XML (alphabetical within their section)
    pages.extend(_collect_pages_alphabetical(content_root, exclude_keys=seen_keys))

    return pages


def _get_project_for_user(
    project_id: str, user_id: str, db: Session,
) -> Project:
    """Fetch a project that belongs to the given user, or raise 404."""
    project = (
        db.query(Project)
        .filter(Project.id == project_id, Project.user_id == user_id)
        .first()
    )
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    return project


def _get_content_root(
    project_id: Optional[str], db: Session, user_id: Optional[str] = None,
) -> Path:
    """Resolve the wiki content root for a project (always canonical/resolved)."""
    if project_id and user_id:
        project = _get_project_for_user(project_id, user_id, db)
        if project.repo_path:
            return _wiki_content_root(project.repo_path)
    return (_APP_ROOT / "wiki" / "en" / "content").resolve()


def _run_generation(job_id: str, repo_path: str, project_id: str) -> None:
    """Blocking function run in a background thread by FastAPI BackgroundTasks."""
    try:
        result = subprocess.run(
            [
                str(PYTHON_BIN), str(SKILL_SCRIPT),
                "--repo_path", repo_path,
                "--project_id", project_id,
            ],
            capture_output=True,
            text=True,
            timeout=600,
            cwd=str(_APP_ROOT),
        )
        if result.returncode == 0:
            _jobs[job_id] = {"status": "done", "message": "Haoli: Wiki generated successfully!"}
        else:
            err = (result.stderr or result.stdout or "Unknown error")[-800:]
            _jobs[job_id] = {"status": "error", "message": err}
    except subprocess.TimeoutExpired:
        _jobs[job_id] = {"status": "error", "message": "Generation timed out (10 min limit)"}
    except Exception as exc:
        _jobs[job_id] = {"status": "error", "message": str(exc)}


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------

@router.get("/wiki/repos", response_model=List[RepoInfo])
async def list_repos(
    user=Depends(AuthService.check_auth),
    db: Session = Depends(get_db),
):
    """List all parsed projects and whether each one has a generated wiki."""
    projects = db.query(Project).filter(Project.user_id == user["user_id"]).all()
    result: List[RepoInfo] = []
    for p in projects:
        rp = p.repo_path or ""
        wiki_exists = bool(rp) and _wiki_content_root(rp).exists()
        result.append(RepoInfo(
            project_id=str(p.id),
            repo_name=p.repo_name,
            branch_name=p.branch_name or "main",
            status=p.status or "unknown",
            repo_path=rp or None,
            wiki_exists=wiki_exists,
        ))
    return result


@router.get("/wiki/pages", response_model=List[WikiPage])
def list_wiki_pages(
    project_id: Optional[str] = None,
    user=Depends(AuthService.check_auth),
    db: Session = Depends(get_db),
):
    """Return wiki pages in wiki_structure.xml order (fallback: alphabetical)."""
    content_root = _get_content_root(project_id, db, user_id=user["user_id"])
    if not content_root.exists():
        return []

    # Try to find wiki_structure.xml via the project's repo_path
    xml_path: Optional[Path] = None
    if project_id:
        project = _get_project_for_user(project_id, user["user_id"], db)
        if project.repo_path:
            candidate = _wiki_structure_xml(project.repo_path)
            if candidate.exists():
                xml_path = candidate

    if xml_path:
        return _pages_from_xml(xml_path, content_root)

    # No XML — return all pages alphabetically
    return _collect_pages_alphabetical(content_root)


@router.get("/wiki/content/{slug:path}", response_model=WikiContent)
def get_wiki_content(
    slug: str,
    project_id: Optional[str] = None,
    user=Depends(AuthService.check_auth),
    db: Session = Depends(get_db),
):
    """Return the markdown content of a single wiki page."""
    content_root = _get_content_root(project_id, db, user_id=user["user_id"])
    try:
        target = (content_root / slug).with_suffix(".md").resolve()
        target.relative_to(content_root)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid wiki slug")

    if not target.exists():
        raise HTTPException(status_code=404, detail=f"Wiki page '{slug}' not found")

    parts = Path(slug).parts
    section = _slug_to_title(parts[0]) if len(parts) > 1 else ""
    title = _slug_to_title(Path(slug).stem)

    return WikiContent(
        title=title,
        section=section,
        slug=slug,
        path=str(target.relative_to(content_root)),
        content=target.read_text(encoding="utf-8"),
    )


@router.post("/wiki/generate", response_model=JobStatus)
async def generate_wiki(
    req: GenerateRequest,
    background_tasks: BackgroundTasks,
    user=Depends(AuthService.check_auth),
    db: Session = Depends(get_db),
):
    """Start wiki generation for a project (runs deepwiki-open-wiki skill)."""
    project = _get_project_for_user(req.project_id, user["user_id"], db)
    if not project.repo_path:
        raise HTTPException(status_code=400, detail="Project has no local repo path")

    if not SKILL_SCRIPT.exists():
        raise HTTPException(
            status_code=500,
            detail=f"Generation script not found: {SKILL_SCRIPT}",
        )
    if not PYTHON_BIN.exists():
        raise HTTPException(
            status_code=500,
            detail=f"Python binary not found: {PYTHON_BIN}",
        )

    job_id = str(uuid.uuid4())
    _jobs[job_id] = {
        "status": "running",
        "message": "Starting wiki generation…",
        "user_id": user["user_id"],
    }
    background_tasks.add_task(_run_generation, job_id, str(project.repo_path), str(project.id))
    return JobStatus(job_id=job_id, status="running", message="Wiki generation started")


@router.get("/wiki/generate/status/{job_id}", response_model=JobStatus)
def get_generate_status(
    job_id: str,
    user=Depends(AuthService.check_auth),
):
    """Poll the status of a wiki generation job."""
    job = _jobs.get(job_id)
    if not job or job.get("user_id") != user["user_id"]:
        raise HTTPException(status_code=404, detail="Job not found")
    return JobStatus(job_id=job_id, status=job["status"], message=job["message"])
