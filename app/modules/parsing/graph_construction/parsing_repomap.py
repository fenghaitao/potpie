import json
import math
import os
import shutil
import subprocess
import tempfile
import warnings
from collections import Counter, defaultdict, namedtuple
from pathlib import Path

import networkx as nx
from grep_ast import TreeContext, filename_to_lang
from pygments.lexers import guess_lexer_for_filename
from pygments.token import Token
from pygments.util import ClassNotFound
from tqdm import tqdm
from tree_sitter import Query, QueryCursor
from tree_sitter_language_pack import get_language, get_parser

from app.core.database import get_db
from app.modules.parsing.graph_construction.parsing_helper import (  # noqa: E402
    ParseHelper,
)
from app.modules.utils.logger import setup_logger

logger = setup_logger(__name__)

# Optional SCIP integrations for precise Python, DML, and C/C++ symbol resolution
try:
    import sys as _sys
    _SCIP_DIR = str(Path(__file__).resolve().parents[4] / "scip")
    if _SCIP_DIR not in _sys.path:
        _sys.path.insert(0, _SCIP_DIR)
    from scip_python import (  # noqa: E402
        load_index as scip_load_index,
        build_document_records as scip_build_document_records,
    )
    from scip_dml import (  # noqa: E402
        gen_scip as dml_gen_scip,
        build_nodes_and_relationship as dml_build_nodes,
    )
    from scip_clang import (  # noqa: E402
        load_index as scip_clang_load_index,
        build_document_records as scip_clang_build_document_records,
        find_scip_clang_binary,
        run_scip_clang,
        CPP_EXTENSIONS,
    )
    _SCIP_AVAILABLE = True
except (
    ImportError,
    ModuleNotFoundError,
    RuntimeError,
    FileNotFoundError,
    OSError,
    IOError,
    Exception,  # catch-all for any other unexpected import-time errors
) as _exc:
    logger.info(f"SCIP integrations unavailable (missing module): {_exc}")
    _SCIP_AVAILABLE = False
    scip_load_index = lambda *args, **kwargs: None
    scip_build_document_records = lambda *args, **kwargs: None
    dml_gen_scip = lambda *args, **kwargs: None
    dml_build_nodes = lambda *args, **kwargs: None
    scip_clang_load_index = lambda *args, **kwargs: None
    scip_clang_build_document_records = lambda *args, **kwargs: None
    find_scip_clang_binary = lambda *args, **kwargs: None
    run_scip_clang = lambda *args, **kwargs: False
    CPP_EXTENSIONS = frozenset({".c", ".cpp", ".cc", ".cxx", ".h", ".hpp"})

# tree_sitter is throwing a FutureWarning
warnings.simplefilter("ignore", category=FutureWarning)
Tag = namedtuple("Tag", "rel_fname fname line end_line name source kind type text".split())

# SCIP symbol-kind → Tag type mapping (used by _scip_tags_for_python)
_SCIP_KIND_TO_TAG_TYPE = {
    "method": "method",
    "class": "class",
    "variable": "variable",
    "module": "module",
}

# Tag type → node-type string used by find_node_by_range for text extraction
_TAG_TYPE_TO_NODE_TYPE = {
    "method": "FUNCTION",
    "function": "FUNCTION",
    "class": "CLASS",
    "interface": "INTERFACE",
}

_REL_KIND_TO_EDGE_TYPE = {
    "imports": "IMPORTS",
    "import": "IMPORTS",    # Python SCIP uses singular "import"
    "implements": "IMPLEMENTS",
    "extends": "EXTENDS",   # DML template-extension uses kind="extends"
    "contains": "CONTAINS",
    "function_call": "REFERENCES",
    "references": "REFERENCES",
}

_SUPPORTED_DML_NODE_TYPES = {"device", "bank", "register", "field", "event", "port",
                             "connect", "implement", "template", "method","interface",
                             "attribute", "group"}

class RepoMap:
    # Parsing logic adapted from aider (https://github.com/paul-gauthier/aider)
    # Modified and customized for potpie's parsing needs with detailed tags, relationship tracking etc

    def __init__(
        self,
        map_tokens=1024,
        root=None,
        main_model=None,
        io=None,
        repo_content_prefix=None,
        verbose=False,
        max_context_window=None,
        map_mul_no_files=8,
    ):
        self.io = io
        self.verbose = verbose

        if not root:
            root = os.getcwd()
        self.root = root

        self.max_map_tokens = map_tokens
        self.map_mul_no_files = map_mul_no_files
        self.max_context_window = max_context_window

        self.repo_content_prefix = repo_content_prefix
        self.parse_helper = ParseHelper(next(get_db()))
        self.python_docs = {}  # populated by _run_scip_indexing for Python files
        self._scip_repo_dir = None   # repo_dir that self.python_docs corresponds to
        self._scip_repo_mtime = None # newest .py mtime when index was built
        self.dml_docs = {}  # populated by _run_scip_indexing for DML files
        self._scip_dml_repo_dir = None   # repo_dir that self.dml_docs corresponds to
        self._scip_dml_repo_mtime: dict[str, float] = {}  # {"project/device.dml": mtime}
        self.cpp_docs = {}  # populated by _run_scip_indexing for C/C++ files
        self._scip_cpp_repo_dir = None   # repo_dir that self.cpp_docs corresponds to
        self._scip_cpp_repo_mtime = None # newest C/C++ mtime when index was built

    def get_repo_map(
        self, chat_files, other_files, mentioned_fnames=None, mentioned_idents=None
    ):
        if self.max_map_tokens <= 0:
            return
        if not other_files:
            return
        if not mentioned_fnames:
            mentioned_fnames = set()
        if not mentioned_idents:
            mentioned_idents = set()

        max_map_tokens = self.max_map_tokens

        # With no files in the chat, give a bigger view of the entire repo
        padding = 4096
        if max_map_tokens and self.max_context_window:
            target = min(
                max_map_tokens * self.map_mul_no_files,
                self.max_context_window - padding,
            )
        else:
            target = 0
        if not chat_files and self.max_context_window and target > 0:
            max_map_tokens = target

        try:
            files_listing = self.get_ranked_tags_map(
                chat_files,
                other_files,
                max_map_tokens,
                mentioned_fnames,
                mentioned_idents,
            )
        except RecursionError:
            self.io.tool_error("Disabling repo map, git repo too large?")
            self.max_map_tokens = 0
            return

        if not files_listing:
            return

        num_tokens = self.token_count(files_listing)
        if self.verbose:
            self.io.tool_output(f"Repo-map: {num_tokens / 1024:.1f} k-tokens")

        if chat_files:
            other = "other "
        else:
            other = ""

        if self.repo_content_prefix:
            repo_content = self.repo_content_prefix.format(other=other)
        else:
            repo_content = ""

        repo_content += files_listing

        return repo_content

    def get_rel_fname(self, fname):
        return os.path.relpath(fname, self.root)

    def split_path(self, path):
        path = os.path.relpath(path, self.root)
        return [path + ":"]

    def save_tags_cache(self):
        pass

    def get_mtime(self, fname):
        try:
            return os.path.getmtime(fname)
        except FileNotFoundError:
            self.io.tool_error(f"File not found error: {fname}")

    def get_tags(self, fname, rel_fname):
        # Check if the file is in the cache and if the modification time has not changed
        file_mtime = self.get_mtime(fname)
        if file_mtime is None:
            return []

        if _SCIP_AVAILABLE:
            # Use SCIP-derived tags for Python files when available
            if fname.endswith(".py") and self.python_docs:
                if rel_fname not in self.python_docs:
                    logger.warning(f"SCIP document record missing for {rel_fname}")
                    return []
                return list(self._scip_tags_for_python(
                    self.python_docs[rel_fname], fname, rel_fname
                ))

            # Use SCIP-derived tags for DML files when available
            if fname.endswith(".dml") and self.dml_docs:
                if rel_fname not in self.dml_docs and Path(rel_fname) not in self.dml_docs:
                    #logger.warning(f"SCIP DML document record missing for {rel_fname}")
                    return []
                return list(self._scip_tags_for_dml(
                    self.dml_docs.get(rel_fname) or self.dml_docs.get(Path(rel_fname)), fname, rel_fname
                ))

            # Use SCIP-derived tags for C/C++ files when available
            file_ext = os.path.splitext(fname)[1]
            if file_ext in CPP_EXTENSIONS and self.cpp_docs:
                if rel_fname not in self.cpp_docs:
                    return []
                return list(self._scip_tags_for_cpp(
                    self.cpp_docs[rel_fname], fname, rel_fname
                ))

        data = list(self.get_tags_raw(fname, rel_fname))

        return data

    def _scip_tags_for_python(self, doc_record, fname, rel_fname):
        """Yield Tag namedtuples from a SCIP DocumentRecord.

        Maps SCIP fully-qualified symbols to the same Tag format that
        tree-sitter get_tags_raw produces.  ``tag.name`` carries the target
        symbol for both defs (the defined symbol) and refs (the referenced /
        callee symbol), so def→ref matching in create_graph is compiler-accurate.

        ``tag.line`` and ``tag.end_line`` come from the SCIP occurrence's
        ``range`` (start) and ``enclosing_range`` (end).  Node text is
        read directly from ``file_lines[line:end_line+1]``.
        """
        # Read file for text extraction
        code = self.io.read_text(fname) or ""
        file_lines = code.splitlines()

        for defn in doc_record.definitions:
            node_text = ""
            end_line = defn.end_line if defn.end_line >= defn.line else defn.line
            node_text = "\n".join(file_lines[defn.line : end_line + 1])
            yield Tag(
                rel_fname=rel_fname,
                fname=fname,
                name=defn.symbol,
                source=None,
                kind="def",
                line=defn.line,
                end_line=end_line,
                type=defn.kind,
                text=node_text,
            )
        for refn in doc_record.references:
            yield Tag(
                rel_fname=rel_fname,
                fname=fname,
                name=refn.target,
                source=refn.source,
                kind="ref",
                line=refn.line,
                end_line=refn.end_line if refn.end_line >= 0 else refn.line,
                type=refn.kind,
                text="",
            )

    def _scip_tags_for_dml(self, doc_record, fname, rel_fname):
        """Yield Tag namedtuples from a DML SCIP DocumentRecord.
        Maps DML SCIP symbols (produced by ``scip_dml.build_nodes_and_relationship``)
        to the same Tag format used by the rest of the graph-construction pipeline.
        - Each *definition* in ``doc_record.definitions`` becomes a ``kind="def"``
          Tag whose ``type`` is ``definition.kind`` (e.g. ``"method"``,
          ``"template"``, ``"implement"``).
        - Each *relationship* in ``doc_record.relationships`` becomes a
          ``kind="ref"`` Tag (sourced from the callee symbol) whose ``type`` is
          ``relationship.kind`` (e.g. ``"implement"``, ``"function_call"``).
        """
        defs_count = 0
        refs_count = 0

        for defn in doc_record.definitions:
            if defn.locations:
                rel_path, start_line, end_line = defn.locations
            else:
                start_line = 0
                end_line = 0
            assert not rel_path or rel_path == rel_fname, f"Definition {defn.symbol} has mismatched rel_path {rel_path} vs {rel_fname}"
            yield Tag(
                rel_fname=rel_fname,
                fname=fname,
                name=defn.symbol if defn.kind == "device" else f"{rel_path}:{defn.symbol}" if rel_path else defn.symbol,
                source=None,
                kind="def",
                line=start_line,
                end_line=end_line if end_line >= 0 else start_line,
                type=defn.kind,
                text=defn.code[0] if defn.code else "",
            )
            defs_count += 1

        for ref in doc_record.references:
            yield Tag(
                rel_fname=rel_fname,
                fname=fname,
                name=f"{ref.callee_file}:{ref.callee}" if ref.callee_file else ref.callee,
                source=f"{ref.caller_file}:{ref.caller}" if ref.caller_file else ref.caller,
                kind="ref",
                line=ref.line,
                end_line=ref.end_line if ref.end_line >= 0 else ref.line,
                type=ref.kind,
                text="",
            )
            refs_count += 1
        logger.info(
            f"Extracted {defs_count} definitions and {refs_count} relationships from SCIP DML record for {doc_record.relative_path}"
        )

    def _scip_tags_for_cpp(self, doc_record, fname, rel_fname):
        """Yield Tag namedtuples from a C/C++ SCIP DocumentRecord.

        Maps scip-clang symbols to the same Tag format that tree-sitter
        get_tags_raw produces.  Follows the same pattern as
        ``_scip_tags_for_python``: definitions become ``kind="def"`` tags,
        references become ``kind="ref"`` tags.

        ``tag.name`` carries the SCIP-derived fully-qualified symbol so that
        def→ref matching in create_graph is compiler-accurate.
        """
        # Read file for text extraction
        code = self.io.read_text(fname) or ""
        file_lines = code.splitlines()

        for defn in doc_record.definitions:
            node_text = ""
            end_line = defn.end_line if defn.end_line >= defn.line else defn.line
            node_text = "\n".join(file_lines[defn.line : end_line + 1])
            yield Tag(
                rel_fname=rel_fname,
                fname=fname,
                name=defn.symbol,
                source=None,
                kind="def",
                line=defn.line,
                end_line=end_line,
                type=defn.kind,
                text=node_text,
            )
        for refn in doc_record.references:
            yield Tag(
                rel_fname=rel_fname,
                fname=fname,
                name=refn.target,
                source=refn.source,
                kind="ref",
                line=refn.line,
                end_line=refn.end_line if refn.end_line >= 0 else refn.line,
                type=refn.kind,
                text="",
            )

    def get_tags_raw(self, fname, rel_fname):
        lang = filename_to_lang(fname)
        if not lang:
            return

        language = get_language(lang)
        parser = get_parser(lang)

        query_scm = get_scm_fname(lang)
        if not query_scm.exists():
            return
        query_scm = query_scm.read_text()

        code = self.io.read_text(fname)
        if not code:
            return
        tree = parser.parse(bytes(code, "utf-8"))
        file_lines = code.splitlines()

        # Run the tags queries
        try:
            query = Query(language, query_scm)
            cursor = QueryCursor(query)
        except Exception as e:
            logger.warning(f"Failed to create query for {fname}: {e}")
            return

        captures = []
        try:
            for _, capture_dict in cursor.matches(tree.root_node):
                for capture_name, nodes in capture_dict.items():
                    for node in nodes:
                        captures.append((node, capture_name))
        except Exception as e:
            logger.warning(f"Failed to execute query matches for {fname}: {e}")
            return

        saw = set()

        for node, tag in captures:
            node_text = node.text.decode("utf-8")

            if tag.startswith("name.definition."):
                kind = "def"
                type = tag.split(".")[-1]

            elif tag.startswith("name.reference."):
                kind = "ref"
                type = tag.split(".")[-1]

            else:
                continue

            saw.add(kind)

            # Enhanced node text extraction for Java methods
            if lang == "java" and type == "method":
                # Handle method calls with object references (e.g., productService.listAllProducts())
                parent = node.parent
                if parent and parent.type == "method_invocation":
                    object_node = parent.child_by_field_name("object")
                    if object_node:
                        node_text = f"{object_node.text.decode('utf-8')}.{node_text}"

            # Extract full source text for definition tags
            text = ""
            tag_end_line = node.end_point[0]
            if kind == "def":
                ts_node_type = _TAG_TYPE_TO_NODE_TYPE.get(type)
                if ts_node_type:
                    ts_node = RepoMap.find_node_by_range(
                        tree.root_node, node.start_point[0], ts_node_type
                    )
                    actual_end = (
                        ts_node.end_point[0] if ts_node else node.start_point[0]
                    )
                    tag_end_line = actual_end
                    text = "\n".join(
                        file_lines[node.start_point[0] : actual_end + 1]
                    )

            result = Tag(
                rel_fname=rel_fname,
                fname=fname,
                name=node_text,
                source=None,
                kind=kind,
                line=node.start_point[0],
                end_line=tag_end_line,
                type=type,
                text=text,
            )

            yield result

        if "ref" in saw:
            return
        if "def" not in saw:
            return

        try:
            lexer = guess_lexer_for_filename(fname, code)
        except ClassNotFound:
            return

        tokens = list(lexer.get_tokens(code))
        tokens = [token[1] for token in tokens if token[0] in Token.Name]

        for token in tokens:
            yield Tag(
                rel_fname=rel_fname,
                fname=fname,
                name=token,
                source=None,
                kind="ref",
                line=-1,
                end_line=-1,
                type="unknown",
                text="",
            )

    @staticmethod
    def get_tags_from_code(fname, code):
        lang = filename_to_lang(fname)
        if not lang:
            return

        language = get_language(lang)
        parser = get_parser(lang)

        query_scm = get_scm_fname(lang)
        if not query_scm.exists():
            return
        query_scm = query_scm.read_text()

        if not code:
            return
        tree = parser.parse(bytes(code, "utf-8"))
        file_lines = code.splitlines()

        # Run the tags queries
        try:
            query = Query(language, query_scm)
            cursor = QueryCursor(query)
        except Exception as e:
            logger.warning(f"Failed to create query for {fname}: {e}")
            return

        captures = []
        try:
            for _, capture_dict in cursor.matches(tree.root_node):
                for capture_name, nodes in capture_dict.items():
                    for node in nodes:
                        captures.append((node, capture_name))
        except Exception as e:
            logger.warning(f"Failed to execute query matches for {fname}: {e}")
            return

        saw = set()
        for node, tag in captures:
            if tag.startswith("name.definition."):
                kind = "def"
                type = tag.split(".")[-1]  #
            elif tag.startswith("name.reference."):
                kind = "ref"
                type = tag.split(".")[-1]  #
            else:
                continue

            saw.add(kind)

            node_text = node.text.decode("utf-8")

            # Extract full source text for definition tags
            text = ""
            tag_end_line = node.end_point[0]
            if kind == "def":
                ts_node_type = _TAG_TYPE_TO_NODE_TYPE.get(type)
                if ts_node_type:
                    ts_node = RepoMap.find_node_by_range(
                        tree.root_node, node.start_point[0], ts_node_type
                    )
                    actual_end = (
                        ts_node.end_point[0] if ts_node else node.start_point[0]
                    )
                    tag_end_line = actual_end
                    text = "\n".join(
                        file_lines[node.start_point[0] : actual_end + 1]
                    )

            result = Tag(
                rel_fname=fname,
                fname=fname,
                name=node_text,
                source=None,
                kind=kind,
                line=node.start_point[0],
                end_line=tag_end_line,
                type=type,
                text=text,
            )

            yield result

        if "ref" in saw:
            return
        if "def" not in saw:
            return

        # We saw defs, without any refs
        # Some tags files only provide defs (cpp, for example)
        # Use pygments to backfill refs

        try:
            lexer = guess_lexer_for_filename(fname, code)
        except ClassNotFound:
            return

        tokens = list(lexer.get_tokens(code))
        tokens = [token[1] for token in tokens if token[0] in Token.Name]

        for token in tokens:
            yield Tag(
                rel_fname=fname,
                fname=fname,
                name=token,
                source=None,
                kind="ref",
                line=-1,
                end_line=-1,
                type="unknown",
                text="",
            )

    def get_ranked_tags(
        self, chat_fnames, other_fnames, mentioned_fnames, mentioned_idents
    ):
        defines = defaultdict(set)
        references = defaultdict(list)
        definitions = defaultdict(set)

        personalization = dict()

        fnames = set(chat_fnames).union(set(other_fnames))
        chat_rel_fnames = set()

        fnames = sorted(fnames)

        # Default personalization for unspecified files is 1/num_nodes
        # https://networkx.org/documentation/stable/_modules/networkx/algorithms/link_analysis/pagerank_alg.html#pagerank
        personalize = 100 / len(fnames)

        fnames = tqdm(fnames)

        for fname in fnames:
            if not Path(fname).is_file():
                if fname not in self.warned_files:
                    if Path(fname).exists():
                        self.io.tool_error(
                            f"Repo-map can't include {fname}, it is not a normal file"
                        )
                    else:
                        self.io.tool_error(
                            f"Repo-map can't include {fname}, it no longer exists"
                        )

                self.warned_files.add(fname)
                continue

            # dump(fname)
            rel_fname = self.get_rel_fname(fname)

            if fname in chat_fnames:
                personalization[rel_fname] = personalize
                chat_rel_fnames.add(rel_fname)

            if rel_fname in mentioned_fnames:
                personalization[rel_fname] = personalize

            tags = list(self.get_tags(fname, rel_fname))
            if tags is None:
                continue

            for tag in tags:
                if tag.kind == "def":
                    defines[tag.name].add(rel_fname)
                    key = (rel_fname, tag.name)
                    definitions[key].add(tag)

                if tag.kind == "ref":
                    references[tag.name].append(rel_fname)

        ##
        # dump(defines)
        # dump(references)
        # dump(personalization)

        if not references:
            references = dict((k, list(v)) for k, v in defines.items())

        # Build a reverse lookup so that short mentioned_idents (e.g.
        # "run") can boost full SCIP symbol keys that contain them.
        # For tree-sitter tags ident == name, so the lookup is identity.
        ident_to_short: dict[str, str] = {}
        for ident_key in set(defines.keys()) | set(references.keys()):
            # For SCIP symbols the short name is tag.name, but we only
            # have the ident key here.  We can derive the short form by
            # checking whether any mentioned_ident is a substring.
            for mi in mentioned_idents:
                if mi in ident_key:
                    ident_to_short[ident_key] = mi
                    break

        idents = set(defines.keys()).intersection(set(references.keys()))

        G = nx.MultiDiGraph()

        for ident in idents:
            definers = defines[ident]
            short = ident_to_short.get(ident)
            if short and short in mentioned_idents:
                mul = 10
            elif ident.startswith("_"):
                mul = 0.1
            else:
                mul = 1

            for referencer, num_refs in Counter(references[ident]).items():
                for definer in definers:
                    # dump(referencer, definer, num_refs, mul)
                    # if referencer == definer:
                    #    continue

                    # scale down so high freq (low value) mentions don't dominate
                    num_refs = math.sqrt(num_refs)

                    G.add_edge(referencer, definer, weight=mul * num_refs, ident=ident)

        if not references:
            pass

        if personalization:
            pers_args = dict(personalization=personalization, dangling=personalization)
        else:
            pers_args = dict()

        try:
            ranked = nx.pagerank(G, weight="weight", **pers_args)
        except ZeroDivisionError:
            return []

        # distribute the rank from each source node, across all of its out edges
        ranked_definitions = defaultdict(float)
        for src in G.nodes:
            src_rank = ranked[src]
            total_weight = sum(
                data["weight"] for _src, _dst, data in G.out_edges(src, data=True)
            )
            # dump(src, src_rank, total_weight)
            for _src, dst, data in G.out_edges(src, data=True):
                data["rank"] = src_rank * data["weight"] / total_weight
                ident = data["ident"]
                ranked_definitions[(dst, ident)] += data["rank"]

        ranked_tags = []
        ranked_definitions = sorted(
            ranked_definitions.items(), reverse=True, key=lambda x: x[1]
        )

        # dump(ranked_definitions)

        for (fname, ident), rank in ranked_definitions:
            if fname in chat_rel_fnames:
                continue
            ranked_tags += list(definitions.get((fname, ident), []))

        rel_other_fnames_without_tags = set(
            self.get_rel_fname(fname) for fname in other_fnames
        )

        fnames_already_included = set(rt[0] for rt in ranked_tags)

        top_rank = sorted(
            [(rank, node) for (node, rank) in ranked.items()], reverse=True
        )
        for rank, fname in top_rank:
            if fname in rel_other_fnames_without_tags:
                rel_other_fnames_without_tags.remove(fname)
            if fname not in fnames_already_included:
                ranked_tags.append((fname,))

        for fname in rel_other_fnames_without_tags:
            ranked_tags.append((fname,))

        return ranked_tags

    def get_ranked_tags_map(
        self,
        chat_fnames,
        other_fnames=None,
        max_map_tokens=None,
        mentioned_fnames=None,
        mentioned_idents=None,
    ):
        if not other_fnames:
            other_fnames = list()
        if not max_map_tokens:
            max_map_tokens = self.max_map_tokens
        if not mentioned_fnames:
            mentioned_fnames = set()
        if not mentioned_idents:
            mentioned_idents = set()

        ranked_tags = self.get_ranked_tags(
            chat_fnames, other_fnames, mentioned_fnames, mentioned_idents
        )

        num_tags = len(ranked_tags)
        lower_bound = 0
        upper_bound = num_tags
        best_tree = None
        best_tree_tokens = 0

        chat_rel_fnames = [self.get_rel_fname(fname) for fname in chat_fnames]

        # Guess a small starting number to help with giant repos
        middle = min(max_map_tokens // 25, num_tags)

        self.tree_cache = dict()

        while lower_bound <= upper_bound:
            tree = self.to_tree(ranked_tags[:middle], chat_rel_fnames)
            num_tokens = self.token_count(tree)

            if num_tokens < max_map_tokens and num_tokens > best_tree_tokens:
                best_tree = tree
                best_tree_tokens = num_tokens

            if num_tokens < max_map_tokens:
                lower_bound = middle + 1
            else:
                upper_bound = middle - 1

            middle = (lower_bound + upper_bound) // 2

        return best_tree

    tree_cache = dict()

    def render_tree(self, abs_fname, rel_fname, lois):
        key = (rel_fname, tuple(sorted(lois)))

        if key in self.tree_cache:
            return self.tree_cache[key]

        code = self.io.read_text(abs_fname) or ""
        if not code.endswith("\n"):
            code += "\n"

        context = TreeContext(
            rel_fname,
            code,
            color=False,
            line_number=False,
            child_context=False,
            last_line=False,
            margin=0,
            mark_lois=False,
            loi_pad=0,
            show_top_of_file_parent_scope=False,
        )

        for start, end in lois:
            context.add_lines_of_interest(range(start, end + 1))
        context.add_context()
        res = context.format()
        self.tree_cache[key] = res
        return res

    @staticmethod
    def create_relationship(
        G, source, target, relationship_type, seen_relationships, extra_data=None
    ):
        """Helper to create relationships with proper direction checking"""
        if source == target:
            return False

        # Determine correct direction based on node types
        source_data = G.nodes[source]
        target_data = G.nodes[target]

        # Prevent duplicate bidirectional relationships
        rel_key = (source, target, relationship_type)
        reverse_key = (target, source, relationship_type)

        if rel_key in seen_relationships or reverse_key in seen_relationships:
            return False

        # Only create relationship if we have right direction:
        # 1. Interface method implementations should point to interface declaration
        # 2. Method calls should point to method definitions
        # 3. Class references should point to class definitions
        valid_direction = False

        if relationship_type == "REFERENCES":
            # Suppress REFERENCES when an EXTENDS edge already exists for the same pair
            if (source, target, "EXTENDS") in seen_relationships:
                return False

            # Implementation -> Interface
            if (
                source_data.get("type") == "FUNCTION"
                and target_data.get("type") == "FUNCTION"
                and "Impl" in source
            ):  # Implementation class
                valid_direction = True

            # Caller -> Callee
            elif source_data.get("type") == "FUNCTION":
                valid_direction = True

            # Class Usage -> Class Definition
            elif target_data.get("type") == "CLASS":
                valid_direction = True

            # Connect -> Interface
            elif target_data.get("type") == "INTERFACE":
                valid_direction = True

        if relationship_type in ("EXTENDS", "IMPORTS", "CONTAINS", "IMPLEMENTS"):
            valid_direction = True

        if valid_direction:
            G.add_edge(source, target, type=relationship_type, **(extra_data or {}))
            seen_relationships.add(rel_key)
            return True

        return False

    @staticmethod
    def _newest_py_mtime(repo_dir: str) -> float:
        """Return the newest mtime among .py files under repo_dir (0 if none)."""
        newest = 0.0
        for root, _dirs, files in os.walk(repo_dir):
            for f in files:
                if f.endswith(".py"):
                    try:
                        mt = os.path.getmtime(os.path.join(root, f))
                        if mt > newest:
                            newest = mt
                    except OSError:
                        pass
        return newest

    @staticmethod
    def _newest_cpp_mtime(repo_dir: str) -> float:
        """Return the newest mtime among C/C++ files under repo_dir (0 if none)."""
        newest = 0.0
        for root, _dirs, files in os.walk(repo_dir):
            for f in files:
                if os.path.splitext(f)[1] in CPP_EXTENSIONS:
                    try:
                        mt = os.path.getmtime(os.path.join(root, f))
                        if mt > newest:
                            newest = mt
                    except OSError:
                        pass
        return newest

    def _run_scip_indexing(self, repo_dir, file_ext=".py"):
        """Run SCIP indexing on repo_dir for the given file extension.

        When ``file_ext`` is ``".py"`` (default), runs ``scip-python`` and
        populates ``self.python_docs``.

        When ``file_ext`` is ``".dml"``, runs ``scip_dml.gen_scip`` +
        ``scip_dml.build_nodes_and_relationship`` via :mod:`scip_dml` and
        populates ``self.dml_docs``.

        When ``file_ext`` is ``".cpp"``, runs ``scip-clang`` and populates
        ``self.cpp_docs``.

        Results are cached per (repo_dir, newest-file-mtime) pair so
        repeated calls with the same unchanged repo are cheap.
        """
        if not _SCIP_AVAILABLE:
            logger.info("SCIP bindings not available, skipping Python/DML/C++ SCIP indexing")
            return
        if file_ext == ".py":
            # ── Python SCIP via scip-python ─────────────────────────────────
            logger.info(f"Running SCIP indexing for Python files in repo_dir: {repo_dir}")
            # ── cache check ──────────────────────────────────────────────────
            current_mtime = self._newest_py_mtime(repo_dir)
            if (
                self._scip_repo_dir == repo_dir
                and self._scip_repo_mtime == current_mtime
                and self.python_docs
            ):
                logger.debug("SCIP index cache hit — reusing previous results")
                return

            scip_output = None
            try:
                with tempfile.NamedTemporaryFile(suffix=".scip", delete=False) as tmp:
                    scip_output = tmp.name

                project_name = os.path.basename(repo_dir) or "project"
                logger.info(f"Running scip-python index on {repo_dir}, output to {scip_output}")

                # scip-python is a Node.js CLI (#!/usr/bin/env node).
                # VSCode debugpy patches subprocess.Popen and intercepts any command
                # whose executable path contains the substring "python", injecting
                # pydevd.py as an argument before the real args.
                # Invoking via `node <abs-path>` avoids the match because the
                # executable seen by debugpy is "node", not "*python*".
                scip_python_bin = os.getenv("SCIP_PYTHON_BIN", shutil.which("scip-python") or "scip-python")
                node_bin = shutil.which("node") or "node"
                logger.debug(
                    f"Resolved scip-python: {scip_python_bin}, node: {node_bin}"
                )

                result = subprocess.run(
                    [
                        node_bin, scip_python_bin, "index",
                        "--cwd", repo_dir,
                        "--project-name", project_name,
                        "--output", scip_output,
                    ],
                    cwd=repo_dir,
                    capture_output=True,
                    text=True,
                    # Keep timeout conservative; consider making configurable
                    # for very large repos via an env var or constructor param.
                    timeout=120,
                )

                if result.returncode == 0 and os.path.exists(scip_output):
                    index = scip_load_index(scip_output)
                    self.python_docs = scip_build_document_records(index)
                    self._scip_repo_dir = repo_dir
                    self._scip_repo_mtime = current_mtime
                    logger.info(
                        f"SCIP indexing completed: {len(self.python_docs)} Python files indexed"
                    )
                    # scip-python may emit harmless warnings on stderr even on
                    # success (e.g. unresolved third-party imports); log at
                    # DEBUG to avoid noisy output.
                    if result.stderr:
                        logger.debug(f"scip-python stderr: {result.stderr[:500]}")
                else:
                    logger.warning(
                        f"scip-python failed (rc={result.returncode}): "
                        f"{result.stderr[:500]}"
                    )
                    self.python_docs = {}

            except FileNotFoundError:
                logger.warning(
                    "scip-python not found on PATH, "
                    "falling back to tree-sitter for Python files"
                )
                self.python_docs = {}
            except subprocess.TimeoutExpired:
                logger.warning(
                    "scip-python timed out after 120s — repo may be too large. "
                    "Falling back to tree-sitter for Python files"
                )
                self.python_docs = {}
            except Exception as e:
                logger.warning(f"SCIP indexing failed: {e}, falling back to tree-sitter")
                self.python_docs = {}
            finally:
                # Clean up temp file in all cases
                if scip_output and os.path.exists(scip_output):
                    try:
                        os.unlink(scip_output)
                    except OSError:
                        pass

        elif file_ext == ".dml":
            # ── DML SCIP via scip/scip_dml.py ───────────────────────────────
            logger.info(f"Running SCIP indexing for DML files in repo_dir: {repo_dir}")
            self.dml_docs = {}

            # ── Step 1: read dlsconfig.json ──────────────────────────────────
            dlsconfig_path = os.path.join(repo_dir, "dlsconfig.json")
            if not os.path.exists(dlsconfig_path):
                # raise FileNotFoundError(
                #     f"dlsconfig.json not found at {dlsconfig_path}. "
                #     "DML SCIP indexing requires a dlsconfig.json file at the repo root "
                #     "that lists the devices to index (see docs/scip_dml_design.md). "
                #     "Graph creation cannot proceed — either add dlsconfig.json or remove "
                #     "'*.dml' from the 'language' list in .potpieallowed.json."
                # )
                logger.warning(
                    f"dlsconfig.json not found at {dlsconfig_path}. Skipping DML SCIP indexing."
                )
                return
            with open(dlsconfig_path, "r", encoding="utf-8") as _f:
                dlsconfig = json.load(_f)

            # ── Step 2: parse devices list ───────────────────────────────────
            # Each entry: {"project": "...", "device": "..."}
            devices = dlsconfig.get("devices", [])
            if not devices:
                logger.warning("dlsconfig.json has no devices; skipping DML SCIP indexing")
                return

            if not isinstance(self._scip_dml_repo_mtime, dict):
                self._scip_dml_repo_mtime = {}

            # ── Steps 3-4: process each device ──────────────────────────────
            for dev_entry in devices:
                project     = dev_entry.get("project", "")
                device_rel  = dev_entry.get("device", "")

                # Cache key: "<project>/<device filename>"
                dparts = Path(device_rel).parts
                if not dparts:
                    logger.warning("Empty device path in dlsconfig.json; skipping DML device entry")
                    continue
                filename = dparts[-1]
                if filename == "device.dml" and len(dparts) >= 2:
                    device_key = dparts[-2]
                else:
                    device_key = filename.split(".dml")[0]

                scip_output = None
                try:
                    with tempfile.NamedTemporaryFile(suffix=".scip", delete=False) as tmp:
                        scip_output = tmp.name

                    logger.info(
                        f"Running scip_dml.gen_scip on device={device_rel}, "
                        f"platform={project}, output={scip_output}"
                    )
                    result = dml_gen_scip(device_rel, project, repo_dir, scip_output)
                    if result is None:
                        logger.warning(f"dml_gen_scip returned None for device={device_rel}")
                        continue
                    device_name, _ = result
                    if not device_name:
                        raise RuntimeError(f"dml_gen_scip failed to return device name for {device_rel}")

                    device_file = str(Path(project + "/" + device_rel))
                    records = dml_build_nodes(device_name, device_file, scip_output, repo_dir, False)
                    if records is None:
                        logger.warning(f"dml_build_nodes returned None for device={device_rel}")
                        continue
                    counts = [0, 0, 0]  # docs, defs, relationships
                    for rec in records:
                        self.dml_docs[rec.relative_path] = rec
                        counts[0] += 1
                        counts[1] += len(rec.definitions)
                        counts[2] += len(rec.references)
                    logger.info(
                        f"SCIP DML indexing completed for {device_key}: "
                        f"{len(records)} DML files indexed, "
                        f"{counts[1]} definitions, {counts[2]} references"
                    )
                except Exception as e:
                    logger.warning(
                        f"SCIP DML indexing failed for {device_key}: {e}, "
                        "falling back to tree-sitter"
                    )
                finally:
                    if scip_output and os.path.exists(scip_output):
                        try:
                            os.unlink(scip_output)
                        except OSError:
                            pass

            self._scip_dml_repo_dir = repo_dir

        elif file_ext == ".cpp":
            # ── C/C++ SCIP via scip-clang ───────────────────────────────────
            logger.info(f"Running SCIP indexing for C/C++ files in repo_dir: {repo_dir}")
            # ── cache check ──────────────────────────────────────────────────
            current_mtime = self._newest_cpp_mtime(repo_dir)
            if (
                self._scip_cpp_repo_dir == repo_dir
                and self._scip_cpp_repo_mtime == current_mtime
                and self.cpp_docs
            ):
                logger.debug("SCIP C/C++ index cache hit — reusing previous results")
                return

            # Verify scip-clang binary is available
            scip_clang_bin = find_scip_clang_binary()
            if not scip_clang_bin:
                logger.warning(
                    "scip-clang not found on PATH or via SCIP_CLANG_BIN. "
                    "Falling back to tree-sitter for C/C++ files. "
                    "Install with: bash code-graph-providers/scip-languages/setup-scip-clang.sh"
                )
                self.cpp_docs = {}
                return

            scip_output = None
            try:
                with tempfile.NamedTemporaryFile(suffix=".scip", delete=False) as tmp:
                    scip_output = tmp.name

                # scip-clang requires a compile_commands.json to know how files
                # are compiled.  Look for it in the repo root.
                compile_commands = os.path.join(repo_dir, "compile_commands.json")
                if not os.path.exists(compile_commands):
                    logger.warning(
                        f"compile_commands.json not found in {repo_dir}. "
                        "scip-clang requires a compilation database. "
                        "Generate one with: cmake -DCMAKE_EXPORT_COMPILE_COMMANDS=ON . "
                        "or bear -- make"
                    )
                    self.cpp_docs = {}
                    return

                logger.info(
                    f"Running scip-clang on {repo_dir}, "
                    f"binary: {scip_clang_bin}, output: {scip_output}"
                )

                success = run_scip_clang(repo_dir, compile_commands, scip_output, timeout=300)

                if success and os.path.exists(scip_output):
                    index = scip_clang_load_index(scip_output)
                    self.cpp_docs = scip_clang_build_document_records(index)
                    self._scip_cpp_repo_dir = repo_dir
                    self._scip_cpp_repo_mtime = current_mtime
                    logger.info(
                        f"SCIP C/C++ indexing completed: {len(self.cpp_docs)} files indexed"
                    )
                else:
                    logger.warning(
                        "scip-clang failed to produce an index. "
                        "Falling back to tree-sitter for C/C++ files. "
                        "Ensure compile_commands.json exists in the project root."
                    )
                    self.cpp_docs = {}

            except FileNotFoundError:
                logger.warning(
                    "scip-clang not found, "
                    "falling back to tree-sitter for C/C++ files"
                )
                self.cpp_docs = {}
            except subprocess.TimeoutExpired:
                logger.warning(
                    "scip-clang timed out after 300s — repo may be too large. "
                    "Falling back to tree-sitter for C/C++ files"
                )
                self.cpp_docs = {}
            except Exception as e:
                logger.warning(f"SCIP C/C++ indexing failed: {e}, falling back to tree-sitter")
                self.cpp_docs = {}
            finally:
                # Clean up temp file in all cases
                if scip_output and os.path.exists(scip_output):
                    try:
                        os.unlink(scip_output)
                    except OSError:
                        pass

    def create_graph(self, repo_dir):
        G = nx.MultiDiGraph()
        defines = defaultdict(set)
        references = defaultdict(set)
        seen_relationships = set()
        # DML file-to-file IMPORTS: collected during tag processing and emitted
        # after the full os.walk loop so the callee file node is guaranteed to exist.
        pending_imports: dict[str, list[tuple[str, int, int]]] = defaultdict(list)

        # Load combined ignore patterns (.gitignore + .potpieignore)
        from app.modules.code_provider.ignore_spec import load_ignore_spec
        _ignore_spec = load_ignore_spec(repo_dir)

        # Load .potpieallowed.json — JSON config with "language" and "includes" sections
        _allowed_suffixes = None
        _include_dirs = None
        _potpieallowedlang_path = os.path.join(repo_dir, ".potpieallowed.json")
        if os.path.exists(_potpieallowedlang_path):
            try:
                with open(_potpieallowedlang_path, "r", encoding="utf-8") as _f:
                    _config = json.load(_f)
                # Parse "language" → _allowed_suffixes (globs like "*.dml" → ".dml")
                _lang_globs = _config.get("language", [])
                if _lang_globs:
                    _allowed_suffixes = set()
                    for _glob in _lang_globs:
                        _suffix = _glob.strip().lstrip("*")
                        if _suffix:
                            _allowed_suffixes.add(_suffix)
                    if not _allowed_suffixes:
                        _allowed_suffixes = None
                # Parse "includes" → _include_dirs (relative paths; normalized to trailing slash)
                _includes_list = _config.get("includes", None)
                if _includes_list:
                    _include_dirs = set()
                    for _inc in _includes_list:
                        _inc = _inc.strip().rstrip("/") + "/"
                        if _inc != "/":
                            _include_dirs.add(_inc)
                    if not _include_dirs:
                        _include_dirs = None
                if _allowed_suffixes:
                    logger.info(
                        f"Loaded .potpieallowed.json language whitelist: {_allowed_suffixes}"
                    )
                if _include_dirs:
                    logger.info(
                        f"Loaded .potpieallowed.json include_dirs ({len(_include_dirs)} entries)"
                    )
            except Exception:
                pass

        # Attempt SCIP indexing before the main walk; _run_scip_indexing
        # no-ops quickly if the indexer is unavailable or the repo has no
        # matching files (the index will simply contain zero documents).
        if (not _allowed_suffixes or ".py" in _allowed_suffixes):
            self._run_scip_indexing(repo_dir, ".py")
        if (not _allowed_suffixes or ".dml" in _allowed_suffixes):
            self._run_scip_indexing(repo_dir, ".dml")
        if (not _allowed_suffixes or _allowed_suffixes & CPP_EXTENSIONS):
            self._run_scip_indexing(repo_dir, ".cpp")

        for root, dirs, files in os.walk(repo_dir):
            # Get relative path from repo_dir to avoid skipping paths that contain .repos_local etc.
            try:
                rel_path = Path(root).relative_to(repo_dir)
                # Handle root directory (rel_path == '.') and convert to tuple
                rel_parts = rel_path.parts if rel_path != Path(".") else ()
            except ValueError:
                # If relative_to fails, skip this path (shouldn't happen in normal os.walk)
                continue

            # Skip .git directory (worktrees have .git as a file, not a directory)
            skip_this_dir = False
            if ".git" in rel_parts:
                # Find where .git appears in the relative path
                for i, part in enumerate(rel_parts):
                    if part == ".git":
                        # Check if this .git is a directory
                        git_path = Path(repo_dir) / Path(*rel_parts[: i + 1])
                        if git_path.is_dir():
                            # Skip this .git directory
                            skip_this_dir = True
                            break
                        # If it's a file, it's a worktree - continue processing
                        break

            if skip_this_dir:
                continue

            # Skip hidden directories except .github, .vscode, etc. that might contain code
            # Only check relative path parts, not the base path
            if any(
                part.startswith(".") and part not in [".github", ".vscode"]
                for part in rel_parts
            ):
                continue

            # Filter by include_dirs whitelist (relative to repo_dir)
            if _include_dirs is not None and rel_path != Path("."):
                rel_path_str = str(rel_path)   # e.g. "srv-pm/code/cbb-punit-wb/punit-wb"
                rel_path_slash = rel_path_str + "/"
                # True if this dir is at or inside one of the include dirs
                is_inside_include = any(
                    rel_path_slash.startswith(inc) for inc in _include_dirs
                )
                # True if some include dir is deeper inside this dir (must descend)
                has_include_below = any(
                    inc.startswith(rel_path_slash) for inc in _include_dirs
                )
                if not is_inside_include and not has_include_below:
                    dirs[:] = []  # prune subdirs — nothing useful below
                    continue      # skip files in this dir
                if not is_inside_include:
                    continue      # descend further but no files to process here

            # Prune dirs in-place to skip ignored directories.
            # IMPORTANT: when an _include_dirs whitelist is active, a directory
            # that is on the path to a whitelisted entry (or is inside one) must
            # never be pruned by the ignore-spec — even if .gitignore matches it
            # (e.g. "*/linux64" or "*/bt").  We only apply the ignore filter to
            # dirs that have no overlap with the include whitelist.
            if _ignore_spec:
                def _dir_needed_by_includes(d_rel_slash: str) -> bool:
                    """Return True if this subdir must be kept to reach an include."""
                    if _include_dirs is None:
                        return False
                    for inc in _include_dirs:
                        # d is inside an include dir, or an include dir descends into d
                        if inc.startswith(d_rel_slash) or d_rel_slash.startswith(inc):
                            return True
                    return False

                def _keep_dir(d: str) -> bool:
                    d_rel = os.path.relpath(os.path.join(root, d), repo_dir)
                    d_rel_slash = d_rel + "/"
                    if _dir_needed_by_includes(d_rel_slash):
                        return True   # whitelist overrides ignore
                    return not _ignore_spec.match_file(d_rel_slash)

                dirs[:] = [d for d in dirs if _keep_dir(d)]

            for file in files:
                # Skip files whose suffix is not in the allowed-language whitelist
                if _allowed_suffixes:
                    file_suffix = os.path.splitext(file)[1]  # e.g. ".py"
                    if file_suffix not in _allowed_suffixes:
                        continue

                file_path = os.path.join(root, file)
                file_rel_path = os.path.relpath(file_path, repo_dir)

                # Skip files matching ignore patterns.
                # Exception: pathspec's gitwildmatch treats a directory pattern
                # (e.g. "*/linux64") as matching ALL files inside that directory,
                # so _ignore_spec.match_file(...) returns True even for files
                # that are explicitly whitelisted in _include_dirs.  If a file
                # sits under a whitelisted include dir, the ignore check is bypassed.
                if _ignore_spec and _ignore_spec.match_file(file_rel_path):
                    file_rel_fwd = file_rel_path.replace(os.sep, "/")
                    if _include_dirs is None or not any(
                        file_rel_fwd.startswith(inc) for inc in _include_dirs
                    ):
                        continue

                if not self.parse_helper.is_text_file(file_path):
                    continue

                file_ext = os.path.splitext(file)[1]
                if file_ext == ".py":
                    using_scip = _SCIP_AVAILABLE and bool(self.python_docs)
                elif file_ext == ".dml":
                    using_scip = _SCIP_AVAILABLE and bool(self.dml_docs)
                elif file_ext in CPP_EXTENSIONS:
                    using_scip = _SCIP_AVAILABLE and bool(self.cpp_docs)
                else:
                    using_scip = False
                tags = self.get_tags(file_path, file_rel_path)
                if tags:
                    logger.info(f"\nProcessing file: {file_rel_path}, {len(tags)} tags found")

                    # Add file node
                    file_node_name = file_rel_path
                    file_text = self.io.read_text(file_path) or ""
                    if not G.has_node(file_node_name):
                        logger.debug(f"Adding node (type=FILE): {file_node_name}")
                        G.add_node(
                            file_node_name,
                            file=file_rel_path,
                            type="FILE",
                            text=file_text,
                            line=0,
                            end_line=0,
                            name=file_node_name,
                        )

                    current_class = None
                    current_class_end_line = -1
                    class_node_name = None
                    current_method = None
                    current_method_end_line = -1

                    # Process all tags in file
                    for tag in tags:
                        if current_class and tag.line > current_class_end_line:
                            current_class = None
                            current_class_end_line = -1

                        if current_method and tag.line > current_method_end_line:
                            current_method = None
                            current_method_end_line = -1

                        if tag.kind == "def":
                            if tag.type == "class":
                                node_type = "CLASS"
                                current_class = tag.name
                                current_class_end_line = tag.end_line
                                current_method = None
                            elif tag.type == "interface":
                                node_type = "INTERFACE"
                                current_class = tag.name
                                current_class_end_line = tag.end_line
                                current_method = None
                            elif tag.type in ["method", "function"]:
                                node_type = "FUNCTION"
                                current_method = tag.name
                                current_method_end_line = tag.end_line
                            elif tag.type == "template":
                                node_type = "TEMPLATE"
                                current_class = tag.name
                                current_class_end_line = tag.end_line
                            elif tag.type in _SUPPORTED_DML_NODE_TYPES:
                                node_type = tag.type.upper()
                                current_class = None
                                current_method = None
                            else:
                                continue

                            # Create fully qualified node name
                            # TODO: we don't handle nested classes or functions yet
                            if using_scip:
                                node_name = tag.name
                            elif node_type in ["CLASS", "INTERFACE"]:
                                 node_name = f"{file_rel_path}:{tag.name}"
                                 class_node_name = node_name
                            elif current_class:
                                node_name = f"{file_rel_path}:{current_class}.{tag.name}"
                            else:
                                node_name = f"{file_rel_path}:{tag.name}"

                            # Source text is pre-computed by get_tags_raw /
                            # _scip_tags_for_python / _scip_tags_for_dml and stored in tag.text
                            node_text = tag.text

                            # Add node
                            if not G.has_node(node_name):
                                logger.debug(f"Adding node (type={node_type}: {node_name})")
                                G.add_node(
                                    node_name,
                                    file=file_rel_path,
                                    line=tag.line,
                                    end_line=tag.end_line,
                                    type=node_type,
                                    name=tag.name,
                                    class_name=current_class,
                                    text=node_text,
                                )

                                # Add CONTAINS relationship from file
                                rel_key = (file_node_name, node_name, "CONTAINS")
                                if rel_key not in seen_relationships:
                                    G.add_edge(
                                        file_node_name,
                                        node_name,
                                        type="CONTAINS",
                                        ident=tag.name,
                                    )
                                    seen_relationships.add(rel_key)

                            # Record definition — use tag.name as the lookup key
                            # (SCIP symbol for Python/DML, short name for tree-sitter)
                            # so def→ref matching is compiler-accurate.
                            defines[tag.name].add((node_name, file_node_name))

                        elif tag.kind == "ref":
                            # DML file-to-file IMPORTS: caller/callee are file paths, not
                            # SCIP symbols, so they will never appear in `defines`.  Handle
                            # them directly here instead of going through the reference loop.
                            if using_scip and tag.type in ("imports", "import"):
                                # Defer: callee file node may not exist yet in the graph.
                                # Collect and emit after the full os.walk loop.
                                # tag.name is the callee (imported file); key by source file.
                                pending_imports[tag.source].append(
                                    (tag.name, tag.line, tag.end_line)
                                )
                                # Do NOT add to references dict — nothing in defines matches a file path
                                continue

                            # Handle references
                            if using_scip:
                                # For SCIP tags, tag.name is the target/callee symbol.
                                # Derive source from the enclosing SCIP definition symbol
                                # tracked in current_method / current_class.
                                source = tag.source
                            elif current_class and current_method:
                                source = f"{file_rel_path}:{current_class}.{current_method}"
                            elif current_method:
                                source = f"{file_rel_path}:{current_method}"
                            elif current_class:
                                source = f"{file_rel_path}:{current_class}"
                            else:
                                source = file_rel_path

                            references[tag.name].add(
                                (
                                    source,
                                    tag.type,
                                    tag.line,
                                    tag.end_line,
                                    file_rel_path,
                                    current_class,
                                    current_method,
                                )
                            )

        # ── Emit deferred DML file-to-file IMPORTS edges ────────────────────
        # All file nodes are now in the graph, so both src and tgt are resolvable.
        rel_type_counts: dict[str, int] = defaultdict(int)

        for src_f, targets in pending_imports.items():
            for tgt_f, ref_line, end_ref_line in targets:
                if G.has_node(src_f) and G.has_node(tgt_f):
                    created = RepoMap.create_relationship(
                        G,
                        src_f,
                        tgt_f,
                        "IMPORTS",
                        seen_relationships,
                        { },
                    )
                    if created:
                        rel_type_counts["IMPORTS"] += 1
                        logger.debug(f"Adding edge IMPORTS: {src_f} -> {tgt_f}")
                else:
                    logger.warning(
                        f"DML/Python IMPORTS edge skipped (node missing): "
                        f"{src_f} -> {tgt_f} "
                        f"(src_exists={G.has_node(src_f)}, tgt_exists={G.has_node(tgt_f)})"
                    )

        for ident, refs in references.items():
            target_nodes = defines.get(ident, set())

            for source, rel_type, line, end_line, src_file, src_class, src_method in refs:
                for target, target_file_node_name in target_nodes:
                    if source == target:
                        continue

                    if G.has_node(source) and G.has_node(target):
                        mapped_rel_type = _REL_KIND_TO_EDGE_TYPE.get(rel_type, "REFERENCES")
                        created = RepoMap.create_relationship(
                            G,
                            source,
                            target,
                            mapped_rel_type,
                            seen_relationships,
                            {
                                "ident": ident,
                                "ref_line": line,
                                "end_ref_line": end_line,
                            },
                        )
                        if created:
                            logger.debug(f"Adding edge {mapped_rel_type}: {source} -> {target} (ident={ident})")
                            rel_type_counts[mapped_rel_type] += 1

                        # For cross-file REFERENCES, also emit a file-level IMPORTS edge
                        # (src_file → target_file_node_name).
                        if (
                            mapped_rel_type == "REFERENCES"
                            and target_file_node_name != src_file
                            and G.has_node(src_file)
                            and G.has_node(target_file_node_name)
                        ):
                            imp_created = RepoMap.create_relationship(
                                G,
                                src_file,
                                target_file_node_name,
                                "IMPORTS",
                                seen_relationships,
                            )
                            if imp_created:
                                rel_type_counts["IMPORTS"] += 1

        rel_type_summary = ", ".join(
            f"{rt}={cnt}" for rt, cnt in sorted(rel_type_counts.items())
        )
        logger.info(
            f"create_graph: relationships created by type — {rel_type_summary or 'none'} "
            f"(total={sum(rel_type_counts.values())})"
        )

        return G

    @staticmethod
    def get_language_for_file(file_path):
        # Map file extensions to tree-sitter languages
        extension = os.path.splitext(file_path)[1].lower()
        language_map = {
            ".py": get_language("python"),
            ".js": get_language("javascript"),
            ".ts": get_language("typescript"),
            ".c": get_language("c"),
            ".cs": get_language("c_sharp"),
            ".cpp": get_language("cpp"),
            ".el": get_language("elisp"),
            ".ex": get_language("elixir"),
            ".exs": get_language("elixir"),
            ".elm": get_language("elm"),
            ".go": get_language("go"),
            ".java": get_language("java"),
            ".ml": get_language("ocaml"),
            ".mli": get_language("ocaml"),
            ".php": get_language("php"),
            ".ql": get_language("ql"),
            ".rb": get_language("ruby"),
            ".rs": get_language("rust"),
        }
        return language_map.get(extension)

    @staticmethod
    def find_node_by_range(root_node, start_line, node_type):
        def traverse(node):
            if node.start_point[0] <= start_line and node.end_point[0] >= start_line:
                if node_type == "FUNCTION" and node.type in [
                    "function_definition",
                    "method",
                    "method_declaration",
                    "function",
                ]:
                    return node
                elif node_type in ["CLASS", "INTERFACE"] and node.type in [
                    "class_definition",
                    "interface",
                    "class",
                    "class_declaration",
                    "interface_declaration",
                ]:
                    return node
                for child in node.children:
                    result = traverse(child)
                    if result:
                        return result
            return None

        return traverse(root_node)

    def to_tree(self, tags, chat_rel_fnames):
        if not tags:
            return ""

        tags = [tag for tag in tags if tag[0] not in chat_rel_fnames]
        # Sort by all fields except 'text' (last field) to avoid comparing large text strings
        tags = sorted(tags, key=lambda t: (t.rel_fname, t.line, t.kind, t.name))

        cur_fname = None
        cur_abs_fname = None
        lois = None
        output = ""

        # add a bogus tag at the end so we trip the this_fname != cur_fname...
        dummy_tag = (None,)
        for tag in tags + [dummy_tag]:
            this_rel_fname = tag[0]

            # ... here ... to output the final real entry in the list
            if this_rel_fname != cur_fname:
                if lois is not None:
                    output += "\n"
                    output += cur_fname + ":\n"
                    output += self.render_tree(cur_abs_fname, cur_fname, lois)
                    lois = None
                elif cur_fname:
                    output += "\n" + cur_fname + "\n"
                if type(tag) is Tag:
                    lois = []
                    cur_abs_fname = tag.fname
                cur_fname = this_rel_fname

            if lois is not None:
                lois.append((tag.line, tag.end_line))

        # truncate long lines, in case we get minified js or something else crazy
        output = "\n".join([line[:100] for line in output.splitlines()]) + "\n"

        return output


def get_scm_fname(lang):
    # Load the tags queries
    try:
        return Path(os.path.dirname(__file__)).joinpath(
            "queries", f"tree-sitter-{lang}-tags.scm"
        )
    except KeyError:
        return
