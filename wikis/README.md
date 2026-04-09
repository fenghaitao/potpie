# Wikis Directory

This directory hosts AI-generated wikis for various codebases. Each subdirectory corresponds to one target repository and contains all wiki pages produced by the *repowiki* pipeline.

## Structure Description

```
wikis/
├── README.md               ← This file
├── dmlc/                   ← Wiki for the DML compiler (DMLC) repository
│   ├── README.md
│   └── .qoder/repowiki/en/content/
├── imhpunit/               ← Wiki for the IMH2 P-Unit DML device model
│   ├── README.md
│   └── wiki/
├── simics-2/               ← Wiki for the primecode-simics validation framework
│   ├── README.md
│   └── .qoder/repowiki/en/content/
└── test-lib/               ← Wiki for the test-lib repository
    ├── README.md
    └── .qoder/repowiki/en/content/
```

Each wiki directory contains:
- A `README.md` describing the source repository, generation steps, and generation history.
- Wiki content pages in Markdown format, organized by topic.

---

## Extension Guidelines

To add a new wiki, create a subdirectory named after the target repository:

```
wikis/<repo-name>/
```

- Use the repository name (or a clear short alias) as the directory name.
- Always include a `README.md` in the wiki directory to document:
  - Source repository and branch
  - Tool / pipeline / configurations or settings used for generation
  - Generation history (date, author, version, notes)
- Place generated Markdown pages under a content subdirectory (e.g., `.qoder/repowiki/en/content/` or `wiki/`).

