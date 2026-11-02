"""AST boundaries for Python/TypeScript, bounded fallback for other text."""
from dataclasses import dataclass
from pathlib import PurePosixPath

@dataclass(frozen=True)
class CodeChunk:
    content: str
    line_start: int
    line_end: int
    symbol: str | None = None

def _bounded(content: str, first: int, symbol: str | None, cap: int):
    current, start, line_no = "", first, first
    for line in content.splitlines(keepends=True):
        while len(line) > cap:
            if current:
                yield CodeChunk(current, start, line_no, symbol)
                current = ""
            yield CodeChunk(line[:cap], line_no, line_no, symbol)
            line = line[cap:]
            start = line_no
        if current and len(current) + len(line) > cap:
            yield CodeChunk(current, start, line_no - 1, symbol)
            current, start = "", line_no
        if not current:
            start = line_no
        current += line
        line_no += 1
    if current.strip():
        yield CodeChunk(current, start, max(start, line_no - 1), symbol)

def chunk_source(path: str, content: str, cap: int = 1800) -> list[CodeChunk]:
    if cap <= 0:
        raise ValueError("Chunk cap must be positive")
    if not content.strip():
        return []
    suffix = PurePosixPath(path).suffix
    if suffix not in (".py", ".ts", ".tsx", ".js", ".jsx"):
        return list(_bounded(content, 1, None, cap))
    from tree_sitter import Language, Parser
    if suffix == ".py":
        import tree_sitter_python
        language = Language(tree_sitter_python.language())
    else:
        import tree_sitter_typescript
        language = Language(tree_sitter_typescript.language_tsx() if suffix in (".tsx", ".jsx") else tree_sitter_typescript.language_typescript())
    data = content.encode("utf-8")
    tree = Parser(language).parse(data)
    if tree.root_node.has_error:
        return list(_bounded(content, 1, None, cap))
    chunks, cursor = [], 0
    for node in tree.root_node.named_children:
        if node.start_byte > cursor:
            gap = data[cursor:node.start_byte].decode("utf-8")
            chunks.extend(_bounded(gap, data[:cursor].count(b"\n") + 1, None, cap))
        name = node.child_by_field_name("name")
        if name is None and node.type in ("decorated_definition", "export_statement"):
            for child in node.named_children:
                name = child.child_by_field_name("name")
                if name is not None:
                    break
        symbol = data[name.start_byte:name.end_byte].decode("utf-8") if name else None
        chunks.extend(_bounded(data[node.start_byte:node.end_byte].decode("utf-8"), node.start_point.row + 1, symbol, cap))
        cursor = node.end_byte
    chunks.extend(_bounded(data[cursor:].decode("utf-8"), data[:cursor].count(b"\n") + 1, None, cap))
    return chunks
