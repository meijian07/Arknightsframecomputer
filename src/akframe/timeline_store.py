"""轴文件库管理（增删改查、重命名、批量删除、外部导入、按帧排序）。

默认扫描项目 maps/ 目录下的 .md / .txt 轴文件；所有写入与删除均做目录越界校验，
防止路径穿越误伤仓库外文件。
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass

from .timeline import _COMMENT_RE, _LIST_RE, match_frame, parse_lines, strip_markup

DEFAULT_TEMPLATE = (
    '# 新轴\n'
    '// 一行一条：帧号 操作说明（例：120 部署干员）\n\n'
    '30 开局准备\n'
)

_INVALID_NAME_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


@dataclass(frozen=True)
class TimelineEntry:
    """轴列表展示条目。"""
    name: str
    path: str
    cue_count: int
    mtime: float
    warning_count: int = 0


class TimelineStore:
    """面向指定目录的 Markdown 轴文件仓储。"""

    EXTS = ('.md', '.txt')

    def __init__(self, directory: str) -> None:
        self.directory = os.path.abspath(directory)

    def ensure_dir(self) -> str:
        os.makedirs(self.directory, exist_ok=True)
        return self.directory

    def _safe_name(self, name: str) -> str:
        clean = (name or '').strip()
        if not clean or clean in ('.', '..'):
            raise ValueError('文件名不能为空')
        if _INVALID_NAME_RE.search(clean) or '/' in clean or '\\' in clean:
            raise ValueError('文件名包含非法字符')
        root, ext = os.path.splitext(clean)
        if not root or root.endswith('.'):
            raise ValueError('文件名无效')
        if ext.lower() not in self.EXTS:
            clean = clean + '.md'
        return clean

    def _assert_inside(self, path: str) -> str:
        abs_p = os.path.abspath(path)
        try:
            common = os.path.commonpath([self.directory, abs_p])
        except ValueError as exc:
            raise ValueError(f'路径越界：{path}') from exc
        if common != self.directory or abs_p == self.directory:
            raise ValueError(f'路径越界：{path}')
        return abs_p

    def _dedup_path(self, filename: str) -> str:
        base, ext = os.path.splitext(filename)
        cand = os.path.join(self.directory, filename)
        idx = 2
        while os.path.exists(cand):
            cand = os.path.join(self.directory, f'{base}_{idx}{ext}')
            idx += 1
        return cand

    def list_entries(self, query: str = '') -> list[TimelineEntry]:
        if not os.path.isdir(self.directory):
            return []
        q = (query or '').strip().lower()
        entries: list[TimelineEntry] = []
        for fn in os.listdir(self.directory):
            if os.path.splitext(fn)[1].lower() not in self.EXTS:
                continue
            full = os.path.join(self.directory, fn)
            if not os.path.isfile(full):
                continue
            if q and q not in fn.lower():
                continue
            try:
                st = os.stat(full)
                text = self.read_file(full)
                tl = parse_lines(text.splitlines(), source=full)
                entries.append(
                    TimelineEntry(
                        name=fn,
                        path=full,
                        cue_count=len(tl.cues),
                        mtime=float(st.st_mtime),
                        warning_count=len(tl.warnings),
                    )
                )
            except OSError:
                continue
        entries.sort(key=lambda e: (-e.mtime, e.name.lower()))
        return entries

    def read_file(self, path: str) -> str:
        abs_p = self._assert_inside(path)
        with open(abs_p, encoding='utf-8-sig') as fh:
            return fh.read()

    def save_file(self, path: str, content: str) -> str:
        self.ensure_dir()
        abs_p = self._assert_inside(path)
        text = (content or '').rstrip('\n') + '\n'
        tmp = abs_p + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as fh:
            fh.write(text)
        os.replace(tmp, abs_p)
        return abs_p

    def create_file(self, name: str = '新轴', content: str | None = None) -> str:
        self.ensure_dir()
        safe = self._safe_name(name)
        target = self._dedup_path(safe)
        body = DEFAULT_TEMPLATE if content is None else content
        return self.save_file(target, body)

    def rename_file(self, path: str, new_name: str) -> str:
        src = self._assert_inside(path)
        if not os.path.isfile(src):
            raise FileNotFoundError(f'文件不存在：{src}')
        safe = self._safe_name(new_name)
        dst = self._assert_inside(os.path.join(self.directory, safe))
        if os.path.normcase(src) == os.path.normcase(dst):
            if src != dst:
                os.replace(src, dst)
            return dst
        if os.path.exists(dst):
            raise FileExistsError(f'目标文件已存在：{safe}')
        os.replace(src, dst)
        return dst

    def delete_files(self, paths: list[str]) -> tuple[list[str], list[tuple[str, str]]]:
        deleted: list[str] = []
        errors: list[tuple[str, str]] = []
        for raw in paths:
            try:
                p = self._assert_inside(raw)
                if not os.path.isfile(p):
                    errors.append((str(raw), '文件不存在'))
                    continue
                os.remove(p)
                deleted.append(p)
            except Exception as exc:  # noqa: BLE001
                errors.append((str(raw), str(exc)))
        return deleted, errors

    def import_file(self, src_path: str) -> str:
        self.ensure_dir()
        abs_src = os.path.abspath(src_path)
        with open(abs_src, encoding='utf-8-sig') as fh:
            content = fh.read()
        fn = os.path.basename(abs_src) or 'imported.md'
        safe = self._safe_name(fn)
        target = self._dedup_path(safe)
        return self.save_file(target, content)


def sort_timeline_text(text: str) -> str:
    """按帧号稳定排序轴块：保留开头的标题/注释块与每条轴附属的多行说明。"""
    lines = (text or '').splitlines()
    header: list[str] = []
    blocks: list[tuple[int, int, bool, list[str]]] = []
    cur_frame: int | None = None
    cur_lines: list[str] = []
    pending = False
    has_multiline = False
    order = 0

    for line in lines:
        if _COMMENT_RE.match(line):
            if cur_frame is None:
                header.append(line)
            else:
                cur_lines.append(line)
            continue
        body = strip_markup(line)
        if not body:
            if cur_frame is None:
                header.append(line)
            else:
                cur_lines.append(line)
            continue
        heading = line.strip().startswith('#')
        hit = match_frame(body)
        is_cue = bool(
            hit is not None
            and (not pending or hit[2] or heading or _LIST_RE.match(line))
        )
        if is_cue and hit is not None:
            if cur_frame is not None:
                blocks.append((cur_frame, order, has_multiline, cur_lines))
                order += 1
            cur_frame = int(hit[0])
            cur_lines = [line]
            pending = not bool(hit[1])
            has_multiline = False
        elif cur_frame is None:
            header.append(line)
        elif heading:
            cur_lines.append(line)
            pending = False
        else:
            cur_lines.append(line)
            if pending:
                has_multiline = True

    if cur_frame is not None:
        blocks.append((cur_frame, order, has_multiline, cur_lines))

    if not blocks:
        return (text or '').rstrip('\n') + ('\n' if (text or '').strip() else '')

    blocks.sort(key=lambda b: (b[0], b[1]))
    out = list(header)
    if out and out[-1].strip():
        out.append('')
    prev_multi = False
    for idx, (_f, _o, is_multi, blines) in enumerate(blocks):
        trimmed = list(blines)
        while trimmed and not trimmed[-1].strip():
            trimmed.pop()
        if prev_multi and trimmed:
            first = trimmed[0]
            h = match_frame(strip_markup(first))
            if h is not None and not h[2] and not first.lstrip().startswith('#') and not _LIST_RE.match(first):
                trimmed[0] = re.sub(r'^(\s*\d+)', r'\1帧', first, count=1)
        out.extend(trimmed)
        prev_multi = is_multi
        if idx < len(blocks) - 1 and any(not s.strip() for s in blines):
            out.append('')
    return '\n'.join(out).rstrip('\n') + '\n'
