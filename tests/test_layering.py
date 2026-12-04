"""Import rules between the packages.

    core      the queue, workers, storage. Imports nothing above it.
    audit     verification methods. May import core.
    adapters  one module or package per benchmark. May import core and audit,
              but not another benchmark's adapter.
    cli       may import anything.

A benchmark stays a plug-in only while these hold, so they are checked here
by reading the import statements.
"""
import ast
import pathlib

PKG = pathlib.Path(__file__).resolve().parents[1] / "src" / "breakwater"
SHARED_ADAPTER_MODULES = {"base", "check", "__init__"}


def imports(path: pathlib.Path) -> set[str]:
    """Absolute breakwater modules a file imports, e.g. 'core.db'."""
    mod = path.relative_to(PKG).with_suffix("").parts
    pkg = mod[:-1]
    out = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.ImportFrom):
            if node.level:
                base = pkg[:len(pkg) - (node.level - 1)] if node.level > 1 else pkg
                target = ".".join(base + tuple((node.module or "").split("."))).strip(".")
                names = [target] + [f"{target}.{a.name}".strip(".") for a in node.names]
            elif node.module and node.module.split(".")[0] == "breakwater":
                target = node.module[len("breakwater"):].lstrip(".")
                names = [target] + [f"{target}.{a.name}".strip(".") for a in node.names]
            else:
                continue
            out.update(n for n in names if n)
        elif isinstance(node, ast.Import):
            out.update(a.name[len("breakwater."):] for a in node.names
                       if a.name.startswith("breakwater."))
    return out


def files(sub: str):
    return sorted((PKG / sub).rglob("*.py"))


def top(mod: str) -> str:
    return mod.split(".")[0]


def test_core_imports_nothing_above_it():
    bad = {str(f.relative_to(PKG)): sorted(m for m in imports(f) if top(m) != "core")
           for f in files("core")}
    assert {k: v for k, v in bad.items() if v} == {}


def test_audit_imports_only_core():
    bad = {str(f.relative_to(PKG)): sorted(m for m in imports(f) if top(m) not in ("core", "audit"))
           for f in files("audit")}
    assert {k: v for k, v in bad.items() if v} == {}


def test_adapters_do_not_import_each_other_or_the_cli():
    bad = {}
    for f in files("adapters"):
        rel = f.relative_to(PKG / "adapters").parts
        own = rel[0].removesuffix(".py")
        hits = []
        for m in imports(f):
            parts = m.split(".")
            if parts[0] in ("cli", "chaos", "k8sbench"):
                hits.append(m)
            elif parts[0] == "adapters" and len(parts) > 1:
                other = parts[1]
                if own in SHARED_ADAPTER_MODULES:
                    if other not in SHARED_ADAPTER_MODULES:
                        hits.append(m)      # the registry loads adapters by name, never by import
                elif other not in SHARED_ADAPTER_MODULES | {own}:
                    hits.append(m)
        if hits:
            bad[str(f.relative_to(PKG))] = sorted(hits)
    assert bad == {}


def test_cli_names_no_specific_adapter():
    """The CLI reaches benchmarks through the registry only."""
    hits = sorted(m for m in imports(PKG / "cli.py")
                  if m.startswith("adapters.") and m.split(".")[1] not in SHARED_ADAPTER_MODULES)
    assert hits == []
