"""
utils.py — GhostBackup shared utilities
"""


def fmt_bytes(b: int) -> str:
    if b >= 1024 ** 3: return f"{b / 1024 ** 3:.1f} GB"
    if b >= 1024 ** 2: return f"{b / 1024 ** 2:.1f} MB"
    if b >= 1024:      return f"{b / 1024:.1f} KB"
    return f"{b} B"


def fmt_duration(s: int) -> str:
    if not s: return "\u2014"
    m, sec = divmod(s, 60)
    h, m   = divmod(m, 60)
    if h:  return f"{h}h {m}m {sec}s"
    if m:  return f"{m}m {sec}s"
    return f"{sec}s"


def path_has_subfolder(path: str, subfolder: str) -> bool:
    """True when subfolder matches whole segments of path, not a substring."""
    parts = [p.lower() for p in str(path or "").replace("\\", "/").split("/") if p]
    wanted = [p.lower() for p in str(subfolder or "").replace("\\", "/").split("/") if p]
    if not wanted:
        return True
    size = len(wanted)
    return any(
        parts[i:i + size] == wanted
        for i in range(len(parts) - size + 1)
    )
