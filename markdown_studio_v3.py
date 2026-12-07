#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Markdown Studio 3.0
Features:
- Multi-document tabs (independent content, path, dirty state, undo history)
- Document outline (H1-H6), click to jump to source
- Image manager: insert/copy images into ./assets and add Markdown links
- Optional Windows clipboard image paste (Pillow + pywin32)
- Optional file drag-and-drop (tkinterdnd2)
- Live HTML preview (tkinterweb; text fallback)
- Markdown syntax highlighting, line numbers, find/replace, shortcuts

Install:
    python -m pip install markdown-it-py tkinterweb pillow
Optional Windows clipboard image:
    python -m pip install pywin32
Optional drag and drop:
    python -m pip install tkinterdnd2

Run:
    python markdown_studio_v3.py
"""

from __future__ import annotations

import html
import os
import re
import shutil
import sys
import tempfile
import tkinter as tk
import webbrowser
from dataclasses import dataclass
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Optional

try:
    from markdown_it import MarkdownIt
except ImportError:
    MarkdownIt = None

try:
    from tkinterweb import HtmlFrame
except ImportError:
    HtmlFrame = None

try:
    from PIL import Image, ImageGrab
except ImportError:
    Image = ImageGrab = None

try:
    import win32clipboard
    import win32con
except ImportError:
    win32clipboard = win32con = None

try:
    from tkinterdnd2 import DND_FILES
except ImportError:
    DND_FILES = None


APP_NAME = "Markdown Studio"
APP_VERSION = "3.0.0"
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp", ".tif", ".tiff"}


# =============================================================================
# Parser / Serializer
# =============================================================================

class MarkdownParser:
    def __init__(self):
        if MarkdownIt is None:
            raise RuntimeError("缺少 markdown-it-py")
        self.engine = MarkdownIt(
            "commonmark",
            {"html": True, "linkify": False, "typographer": False},
        )
        self.engine.enable("table")
        self.engine.enable("strikethrough")

    def parse(self, source: str):
        source = source or ""
        return {
            "source": source,
            "tokens": self.engine.parse(source),
            "html": self.engine.render(source),
        }

    def read_file(self, path: str | Path):
        return self.parse(Path(path).read_text(encoding="utf-8-sig"))


class MarkdownSerializer:
    CSS = r"""
    * { box-sizing: border-box; }
    body {
      max-width: 980px; margin: 0 auto; padding: 34px 42px 70px;
      color: #24292f; background: #fff;
      font: 16px/1.78 -apple-system, BlinkMacSystemFont, "Segoe UI",
            "Microsoft YaHei", Arial, sans-serif; overflow-wrap: anywhere;
    }
    h1,h2,h3,h4,h5,h6 { line-height: 1.35; margin: 1.45em 0 .65em; }
    h1 { font-size: 2em; border-bottom: 1px solid #d8dee4; padding-bottom: .3em; }
    h2 { font-size: 1.55em; border-bottom: 1px solid #d8dee4; padding-bottom: .3em; }
    h3 { font-size: 1.25em; }
    p { margin: .85em 0; }
    a { color: #0969da; text-decoration: none; }
    a:hover { text-decoration: underline; }
    blockquote { margin: 1em 0; padding: .15em 1em; color: #57606a;
      border-left: 4px solid #d0d7de; background: #f6f8fa; }
    pre { overflow: auto; padding: 16px; border-radius: 8px; background: #f6f8fa; }
    code { padding: .15em .35em; border-radius: 4px; background: #eff1f3;
      font-family: Consolas, "Cascadia Code", monospace; }
    pre code { padding: 0; background: transparent; }
    table { border-collapse: collapse; width: 100%; margin: 1em 0; }
    th,td { border: 1px solid #d0d7de; padding: 7px 12px; text-align: left; }
    th { background: #f6f8fa; }
    tr:nth-child(even) { background: #fbfcfd; }
    img { max-width: 100%; height: auto; }
    hr { border: 0; border-top: 1px solid #d8dee4; margin: 2em 0; }
    """

    def __init__(self, parser):
        self.parser = parser

    def serialize(self, source):
        text = (source or "").replace("\r\n", "\n").replace("\r", "\n").rstrip()
        return text + "\n" if text else ""

    def to_html(self, source, title="Markdown Document", base_path=None):
        body = self.parser.parse(source)["html"]
        base = ""
        if base_path:
            base = f'<base href="{html.escape(Path(base_path).resolve().as_uri(), quote=True)}">'
        return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(title)}</title>{base}<style>{self.CSS}</style>
</head><body>{body}</body></html>"""

    def write_markdown(self, source, path):
        Path(path).write_text(self.serialize(source), encoding="utf-8")

    def write_html(self, source, path, title, base_path):
        Path(path).write_text(self.to_html(source, title, base_path), encoding="utf-8")


# =============================================================================
# Editor widgets
# =============================================================================

class LineNumberCanvas(tk.Canvas):
    def __init__(self, master, text_widget):
        super().__init__(master, width=46, highlightthickness=0, background="#f5f6f8")
        self.text_widget = text_widget

    def redraw(self, *_):
        self.delete("all")
        index = self.text_widget.index("@0,0")
        while True:
            info = self.text_widget.dlineinfo(index)
            if info is None:
                break
            y = info[1]
            line = index.split(".")[0]
            self.create_text(39, y, anchor="ne", text=line,
                             fill="#9aa1aa", font=("Consolas", 9))
            next_index = self.text_widget.index(f"{index}+1line")
            if next_index == index:
                break
            index = next_index


@dataclass
class DocumentState:
    path: Optional[Path] = None
    dirty: bool = False


class DocumentTab:
    """A single document's editor and preview state."""

    def __init__(self, app, initial_text="", path=None):
        self.app = app
        self.state = DocumentState(Path(path) if path else None, False)
        self.frame = ttk.Frame(app.notebook)
        self.preview_job = None
        self.highlight_job = None
        self.zoom = app.zoom
        self._build(initial_text)
        self.editor.edit_modified(False)
        self.refresh_outline()
        self.schedule_preview()
        self.schedule_highlight()

    def _build(self, initial_text):
        app = self.app
        split = ttk.Panedwindow(self.frame, orient=tk.HORIZONTAL)
        split.pack(fill=tk.BOTH, expand=True)

        left = ttk.Frame(split)
        right = ttk.Frame(split)
        split.add(left, weight=1)
        split.add(right, weight=1)

        head = ttk.Frame(left)
        head.pack(fill=tk.X, pady=(2, 5))
        ttk.Label(head, text="Markdown 源码",
                  font=("Microsoft YaHei UI", 10, "bold")).pack(side=tk.LEFT)
        ttk.Label(head, text="  ·  Ctrl+B 粗体  Ctrl+I 斜体  Tab 缩进",
                  foreground="#7b8490").pack(side=tk.LEFT)

        editor_box = ttk.Frame(left)
        editor_box.pack(fill=tk.BOTH, expand=True)
        self.editor = tk.Text(
            editor_box, undo=True, maxundo=-1, autoseparators=True,
            wrap=tk.NONE, font=("Consolas", self.zoom), padx=10, pady=8,
            borderwidth=0, relief=tk.FLAT, bg="#fff", fg="#24292f",
            insertbackground="#24292f", selectbackground="#cfe8ff",
            tabs=("4c",)
        )
        self.gutter = LineNumberCanvas(editor_box, self.editor)
        self.gutter.pack(side=tk.LEFT, fill=tk.Y)
        self.editor.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.editor_y = ttk.Scrollbar(editor_box, orient=tk.VERTICAL,
                                      command=self.editor.yview)
        self.editor_y.pack(side=tk.RIGHT, fill=tk.Y)
        self.editor.configure(yscrollcommand=self._on_scroll)
        ttk.Scrollbar(left, orient=tk.HORIZONTAL,
                      command=self.editor.xview).pack(fill=tk.X)

        self.editor.insert("1.0", initial_text)

        preview_head = ttk.Frame(right)
        preview_head.pack(fill=tk.X, pady=(2, 5))
        ttk.Label(preview_head, text="实时预览",
                  font=("Microsoft YaHei UI", 10, "bold")).pack(side=tk.LEFT)

        self.preview_host = ttk.Frame(right)
        self.preview_host.pack(fill=tk.BOTH, expand=True)
        if HtmlFrame:
            try:
                self.preview = HtmlFrame(self.preview_host, messages_enabled=False)
                self.preview.pack(fill=tk.BOTH, expand=True)
                self.html_preview = True
            except Exception:
                self.html_preview = False
                self._build_text_preview()
        else:
            self.html_preview = False
            self._build_text_preview()

        self._configure_tags()
        self.editor.bind("<<Modified>>", self._on_modified)
        self.editor.bind("<KeyRelease>", self._on_key)
        self.editor.bind("<ButtonRelease-1>", lambda _e: app.update_status())
        self.editor.bind("<MouseWheel>", lambda _e: self.gutter.redraw(), add="+")
        self.editor.bind("<Tab>", self._tab)
        self.editor.bind("<Shift-Tab>", self._shift_tab)
        self.editor.bind("<Return>", self._enter)
        self.editor.bind("<Control-b>", lambda e: self._wrap("**", "**"))
        self.editor.bind("<Control-i>", lambda e: self._wrap("*", "*"))
        self.editor.bind("<Control-k>", lambda e: self._wrap("[", "](https://)"))
        self.editor.bind("<Control-MouseWheel>", self._zoom_wheel)

        # tkinterdnd2 is optional; when installed, files can be dropped on editor.
        if DND_FILES:
            try:
                self.editor.drop_target_register(DND_FILES)
                self.editor.dnd_bind("<<Drop>>", self._on_drop)
            except Exception:
                pass

    def _build_text_preview(self):
        self.preview_text = tk.Text(self.preview_host, wrap=tk.WORD, state=tk.DISABLED,
                                    font=("Microsoft YaHei UI", 10), padx=14, pady=12,
                                    bg="#fbfcfe", fg="#24292f", relief=tk.FLAT)
        scroll = ttk.Scrollbar(self.preview_host, orient=tk.VERTICAL,
                               command=self.preview_text.yview)
        self.preview_text.configure(yscrollcommand=scroll.set)
        scroll.pack(side=tk.RIGHT, fill=tk.Y)
        self.preview_text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

    def _configure_tags(self):
        e = self.editor
        e.tag_configure("md_heading", foreground="#8250df",
                        font=("Consolas", self.zoom, "bold"))
        e.tag_configure("md_marker", foreground="#cf222e",
                        font=("Consolas", self.zoom, "bold"))
        e.tag_configure("md_bold", foreground="#0550ae",
                        font=("Consolas", self.zoom, "bold"))
        e.tag_configure("md_italic", foreground="#6639ba",
                        font=("Consolas", self.zoom, "italic"))
        e.tag_configure("md_code", foreground="#116329", background="#f0f3f6")
        e.tag_configure("md_link", foreground="#0969da", underline=True)
        e.tag_configure("md_quote", foreground="#6e7781")
        e.tag_configure("md_list", foreground="#953800",
                        font=("Consolas", self.zoom, "bold"))
        e.tag_configure("md_fence", foreground="#cf222e")
        e.tag_configure("md_image", foreground="#8250df", underline=True)

    def text(self):
        return self.editor.get("1.0", "end-1c")

    def title(self):
        return self.state.path.name if self.state.path else "未命名.md"

    def mark_dirty(self, dirty=True):
        self.state.dirty = dirty
        self.app.update_tab_label(self)

    def _on_modified(self, _event=None):
        if self.editor.edit_modified():
            if not self.app.loading:
                self.mark_dirty(True)
                self.schedule_preview()
                self.schedule_highlight()
                self.refresh_outline()
            self.editor.edit_modified(False)
            self.gutter.redraw()

    def _on_key(self, _event=None):
        self.app.update_status()
        self.gutter.redraw()
        self.schedule_highlight()

    def _on_scroll(self, first, last):
        self.editor_y.set(first, last)
        self.gutter.redraw()

    def _tab(self, _event=None):
        try:
            if self.editor.tag_ranges("sel"):
                start = self.editor.index("sel.first linestart")
                end = self.editor.index("sel.last lineend")
                lines = self.editor.get(start, end).splitlines(True)
                self.editor.delete(start, end)
                self.editor.insert(start, "".join("    " + line for line in lines))
            else:
                self.editor.insert(tk.INSERT, "    ")
        except tk.TclError:
            self.editor.insert(tk.INSERT, "    ")
        return "break"

    def _shift_tab(self, _event=None):
        try:
            start = self.editor.index("sel.first linestart")
            end = self.editor.index("sel.last lineend")
        except tk.TclError:
            start = self.editor.index("insert linestart")
            end = self.editor.index("insert lineend")
        lines = self.editor.get(start, end).splitlines(True)
        lines = [x[4:] if x.startswith("    ") else x[1:] if x.startswith("\t") else x
                 for x in lines]
        self.editor.delete(start, end)
        self.editor.insert(start, "".join(lines))
        return "break"

    def _enter(self, _event=None):
        line = self.editor.get("insert linestart", "insert")
        indent = re.match(r"[ \t]*", line).group(0)
        match = re.match(r"^(\s*)([-+*]|\d+[.)])\s+", line)
        if match:
            marker = match.group(2)
            if marker[0].isdigit():
                marker = f"{int(re.match(r'\d+', marker).group()) + 1}. "
            else:
                marker += " "
            indent = match.group(1) + marker
        self.editor.insert(tk.INSERT, "\n" + indent)
        return "break"

    def _wrap(self, before, after):
        try:
            start, end = self.editor.index("sel.first"), self.editor.index("sel.last")
            selected = self.editor.get(start, end)
            self.editor.delete(start, end)
            self.editor.insert(start, before + selected + after)
            self.editor.tag_add("sel", f"{start}+{len(before)}c",
                                f"{start}+{len(before)+len(selected)}c")
        except tk.TclError:
            self.editor.insert(tk.INSERT, before + after)
            self.editor.mark_set(tk.INSERT, f"insert-{len(after)}c")
        return "break"

    def _zoom_wheel(self, event):
        self.app.change_zoom(1 if event.delta > 0 else -1)
        return "break"

    def schedule_preview(self):
        if self.preview_job:
            self.app.root.after_cancel(self.preview_job)
        self.preview_job = self.app.root.after(350, self.refresh_preview)

    def refresh_preview(self):
        self.preview_job = None
        source = self.text()
        base = self.state.path.parent if self.state.path else Path.cwd()
        title = self.title()
        try:
            document = self.app.serializer.to_html(source, title, base)
            if self.html_preview:
                self.preview.load_html(document)
            else:
                self._fallback_preview()
        except Exception as exc:
            self.app.status_var.set(f"预览错误：{exc}")

    def _fallback_preview(self):
        widget = self.preview_text
        widget.configure(state=tk.NORMAL)
        widget.delete("1.0", tk.END)
        for token in self.app.parser.parse(self.text())["tokens"]:
            if token.type == "heading_open":
                widget.insert(tk.END, "")
            elif token.type == "inline":
                widget.insert(tk.END, token.content + "\n\n")
            elif token.type in ("fence", "code_block"):
                widget.insert(tk.END, token.content + "\n")
            elif token.type == "hr":
                widget.insert(tk.END, "─" * 42 + "\n\n")
        widget.configure(state=tk.DISABLED)

    def schedule_highlight(self):
        if self.highlight_job:
            self.app.root.after_cancel(self.highlight_job)
        self.highlight_job = self.app.root.after(130, self.highlight)

    def highlight(self):
        self.highlight_job = None
        source = self.text()
        tags = ("md_heading", "md_marker", "md_bold", "md_italic", "md_code",
                "md_link", "md_quote", "md_list", "md_fence", "md_image")
        for tag in tags:
            self.editor.tag_remove(tag, "1.0", tk.END)
        fenced = False
        for number, line in enumerate(source.split("\n"), 1):
            stripped = line.lstrip()
            if re.match(r"^\s*(```|~~~)", line):
                fenced = not fenced
                self.editor.tag_add("md_fence", f"{number}.0", f"{number}.end")
                continue
            if fenced:
                self.editor.tag_add("md_code", f"{number}.0", f"{number}.end")
                continue
            if re.match(r"^\s{0,3}#{1,6}\s", line):
                self.editor.tag_add("md_heading", f"{number}.0", f"{number}.end")
            if re.match(r"^\s*>", line):
                self.editor.tag_add("md_quote", f"{number}.0", f"{number}.end")
            patterns = [
                (r"!\[[^\]]*\]\([^)]+\)", "md_image"),
                (r"\[[^\]]+\]\([^)]+\)", "md_link"),
                (r"`[^`]+`", "md_code"),
                (r"\*\*.+?\*\*|__.+?__", "md_bold"),
                (r"(?<!\*)\*[^*\n]+\*(?!\*)|(?<!_)_[^_\n]+_(?!_)", "md_italic"),
                (r"^\s*(?:[-+*]|\d+[.)])\s+", "md_list"),
            ]
            for pattern, tag in patterns:
                for match in re.finditer(pattern, line):
                    self.editor.tag_add(tag, f"{number}.{match.start()}",
                                        f"{number}.{match.end()}")
        self.editor.tag_raise("sel")
        self.gutter.redraw()

    def refresh_outline(self):
        self.app.update_outline(self)

    def _on_drop(self, event):
        try:
            paths = self.app.root.tk.splitlist(event.data)
            for raw in paths:
                path = Path(raw.strip("{}"))
                if path.suffix.lower() in IMAGE_EXTENSIONS and path.exists():
                    self.app.insert_image_file(path, self)
                elif path.suffix.lower() in {".md", ".markdown", ".txt"} and path.exists():
                    self.app.open_file(str(path))
        except Exception as exc:
            self.app.status_var.set(f"拖放处理失败：{exc}")


# =============================================================================
# Main application
# =============================================================================

class MarkdownEditorApp:
    INDENT = "    "

    def __init__(self, root):
        self.root = root
        self.root.title(f"{APP_NAME} {APP_VERSION}")
        self.root.geometry("1550x940")
        self.root.minsize(1100, 680)
        self.parser = MarkdownParser()
        self.serializer = MarkdownSerializer(self.parser)
        self.tabs: list[DocumentTab] = []
        self.loading = False
        self.zoom = 11
        self.status_var = tk.StringVar(value="就绪")
        self.position_var = tk.StringVar(value="行 1，列 1")

        self._build_menu()
        self._build_toolbar()
        self._build_workspace()
        self._build_statusbar()
        self._bind_shortcuts()

        self.new_file(initial_text=self._welcome_text())
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)

    @staticmethod
    def _welcome_text():
        return """# Markdown Studio 3.0

欢迎使用 Markdown Studio 3.0。

## 本次新增

- **文档大纲**：自动提取 H1-H6，点击标题跳转。
- **多标签页**：同时打开多个 Markdown 文档，每个文档独立保存。
- **图片管理**：插入图片时复制到当前文档目录下的 `assets` 文件夹。

## 图片示例

通过工具栏“插入图片”选择图片，程序会自动复制图片并插入相对路径。

## 表格

| 模块 | 功能 |
| --- | --- |
| Outline | 文档目录 |
| Tabs | 多文档管理 |
| Assets | 图片资源管理 |

> 可以尝试新建多个标签页，打开不同文档并分别编辑。
"""

    def _build_menu(self):
        menubar = tk.Menu(self.root)

        file_menu = tk.Menu(menubar, tearoff=False)
        file_menu.add_command(label="新建标签页", accelerator="Ctrl+N", command=self.new_file)
        file_menu.add_command(label="打开文件...", accelerator="Ctrl+O", command=self.open_dialog)
        file_menu.add_command(label="保存当前", accelerator="Ctrl+S", command=self.save_current)
        file_menu.add_command(label="全部保存", command=self.save_all)
        file_menu.add_command(label="另存为...", accelerator="Ctrl+Shift+S", command=self.save_as)
        file_menu.add_separator()
        file_menu.add_command(label="导出 HTML...", command=self.export_html)
        file_menu.add_command(label="关闭当前标签页", accelerator="Ctrl+W", command=self.close_current_tab)
        file_menu.add_separator()
        file_menu.add_command(label="退出", command=self.on_close)
        menubar.add_cascade(label="文件", menu=file_menu)

        edit_menu = tk.Menu(menubar, tearoff=False)
        edit_menu.add_command(label="撤销", accelerator="Ctrl+Z", command=lambda: self.current_editor_action("edit_undo"))
        edit_menu.add_command(label="重做", accelerator="Ctrl+Y", command=lambda: self.current_editor_action("edit_redo"))
        edit_menu.add_separator()
        edit_menu.add_command(label="查找 / 替换", accelerator="Ctrl+H", command=self.show_find)
        edit_menu.add_command(label="插入图片...", accelerator="Ctrl+Shift+I", command=self.choose_image)
        edit_menu.add_command(label="粘贴剪贴板图片", accelerator="Ctrl+Shift+V", command=self.paste_clipboard_image)
        menubar.add_cascade(label="编辑", menu=edit_menu)

        view_menu = tk.Menu(menubar, tearoff=False)
        view_menu.add_command(label="刷新预览", accelerator="F5", command=self.refresh_current_preview)
        view_menu.add_command(label="浏览器预览", command=self.browser_preview)
        view_menu.add_command(label="放大字体", command=lambda: self.change_zoom(1))
        view_menu.add_command(label="缩小字体", command=lambda: self.change_zoom(-1))
        menubar.add_cascade(label="视图", menu=view_menu)

        help_menu = tk.Menu(menubar, tearoff=False)
        help_menu.add_command(label="快捷键说明", command=self.show_shortcuts)
        help_menu.add_command(label="关于", command=self.show_about)
        menubar.add_cascade(label="帮助", menu=help_menu)
        self.root.config(menu=menubar)

    def _build_toolbar(self):
        bar = ttk.Frame(self.root, padding=(7, 6))
        bar.pack(fill=tk.X)
        actions = [
            ("新建", self.new_file), ("打开", self.open_dialog),
            ("保存", self.save_current), ("全部保存", self.save_all),
            ("粗体", lambda: self.wrap_current("**", "**")),
            ("斜体", lambda: self.wrap_current("*", "*")),
            ("代码", lambda: self.wrap_current("`", "`")),
            ("链接", lambda: self.wrap_current("[", "](https://)")),
            ("插入图片", self.choose_image),
            ("粘贴图片", self.paste_clipboard_image),
            ("浏览器预览", self.browser_preview),
        ]
        for label, command in actions:
            ttk.Button(bar, text=label, command=command).pack(side=tk.LEFT, padx=2)
        ttk.Separator(bar, orient=tk.VERTICAL).pack(side=tk.LEFT, fill=tk.Y, padx=7)
        ttk.Button(bar, text="−", width=3, command=lambda: self.change_zoom(-1)).pack(side=tk.RIGHT)
        ttk.Button(bar, text="+", width=3, command=lambda: self.change_zoom(1)).pack(side=tk.RIGHT)
        ttk.Label(bar, text="字号").pack(side=tk.RIGHT, padx=4)

    def _build_workspace(self):
        outer = ttk.Panedwindow(self.root, orient=tk.HORIZONTAL)
        outer.pack(fill=tk.BOTH, expand=True, padx=8, pady=(0, 6))

        self.sidebar = ttk.Frame(outer, width=245)
        content = ttk.Frame(outer)
        outer.add(self.sidebar, weight=0)
        outer.add(content, weight=1)

        outline_head = ttk.Frame(self.sidebar)
        outline_head.pack(fill=tk.X, pady=(3, 5))
        ttk.Label(outline_head, text="文档大纲",
                  font=("Microsoft YaHei UI", 10, "bold")).pack(side=tk.LEFT)
        ttk.Button(outline_head, text="↻", width=3,
                   command=self.refresh_current_outline).pack(side=tk.RIGHT)

        tree_frame = ttk.Frame(self.sidebar)
        tree_frame.pack(fill=tk.BOTH, expand=True)
        self.outline = ttk.Treeview(tree_frame, show="tree", selectmode="browse")
        outline_scroll = ttk.Scrollbar(tree_frame, orient=tk.VERTICAL,
                                       command=self.outline.yview)
        self.outline.configure(yscrollcommand=outline_scroll.set)
        outline_scroll.pack(side=tk.RIGHT, fill=tk.Y)
        self.outline.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.outline.bind("<<TreeviewSelect>>", self._outline_selected)

        asset_box = ttk.LabelFrame(self.sidebar, text="图片资源", padding=6)
        asset_box.pack(fill=tk.X, pady=(8, 0))
        ttk.Button(asset_box, text="插入图片...", command=self.choose_image).pack(fill=tk.X, pady=2)
        ttk.Button(asset_box, text="打开 assets 文件夹",
                   command=self.open_assets_folder).pack(fill=tk.X, pady=2)
        self.asset_info = ttk.Label(asset_box, text="当前文档尚未保存",
                                    foreground="#777", wraplength=210)
        self.asset_info.pack(fill=tk.X, pady=(4, 0))

        self.notebook = ttk.Notebook(content)
        self.notebook.pack(fill=tk.BOTH, expand=True)
        self.notebook.bind("<<NotebookTabChanged>>", self._on_tab_changed)
        self.notebook.bind("<Button-3>", self._on_tab_right_click)

    def _build_statusbar(self):
        bar = ttk.Frame(self.root, padding=(8, 4))
        bar.pack(fill=tk.X, side=tk.BOTTOM)
        ttk.Label(bar, textvariable=self.status_var).pack(side=tk.LEFT, fill=tk.X, expand=True)
        ttk.Label(bar, textvariable=self.position_var).pack(side=tk.RIGHT)

    def _bind_shortcuts(self):
        self.root.bind_all("<Control-n>", lambda e: self.new_file())
        self.root.bind_all("<Control-o>", lambda e: self.open_dialog())
        self.root.bind_all("<Control-s>", lambda e: self.save_current())
        self.root.bind_all("<Control-Shift-S>", lambda e: self.save_as())
        self.root.bind_all("<Control-w>", lambda e: self.close_current_tab())
        self.root.bind_all("<Control-h>", lambda e: self.show_find())
        self.root.bind_all("<Control-Shift-i>", lambda e: self.choose_image())
        self.root.bind_all("<Control-Shift-v>", lambda e: self.paste_clipboard_image())
        self.root.bind_all("<F5>", lambda e: self.refresh_current_preview())
        self.root.bind_all("<Control-plus>", lambda e: self.change_zoom(1))
        self.root.bind_all("<Control-equal>", lambda e: self.change_zoom(1))
        self.root.bind_all("<Control-minus>", lambda e: self.change_zoom(-1))

    # -- tabs and current document ------------------------------------------

    def current_tab(self):
        selected = self.notebook.select()
        if not selected:
            return None
        for tab in self.tabs:
            if str(tab.frame) == selected:
                return tab
        return None

    def new_file(self, initial_text="", path=None):
        tab = DocumentTab(self, initial_text, path)
        self.tabs.append(tab)
        self.notebook.add(tab.frame, text=tab.title())
        self.notebook.select(tab.frame)
        self.update_tab_label(tab)
        self.update_outline(tab)
        self.update_status()
        return tab

    def update_tab_label(self, tab):
        try:
            label = ("● " if tab.state.dirty else "") + tab.title()
            self.notebook.tab(tab.frame, text=label)
        except tk.TclError:
            pass
        if self.current_tab() is tab:
            self.root.title(f"{'* ' if tab.state.dirty else ''}{tab.title()} - {APP_NAME} {APP_VERSION}")

    def _on_tab_changed(self, _event=None):
        tab = self.current_tab()
        if tab:
            self.update_outline(tab)
            self.update_status()
            self.update_asset_info(tab)
            self.root.title(f"{'* ' if tab.state.dirty else ''}{tab.title()} - {APP_NAME} {APP_VERSION}")

    def _on_tab_right_click(self, event):
        try:
            index = self.notebook.index(f"@{event.x},{event.y}")
            self.notebook.select(index)
            menu = tk.Menu(self.root, tearoff=False)
            menu.add_command(label="关闭当前标签页", command=self.close_current_tab)
            menu.add_command(label="保存当前标签页", command=self.save_current)
            menu.tk_popup(event.x_root, event.y_root)
        except tk.TclError:
            pass

    def close_current_tab(self):
        tab = self.current_tab()
        if not tab:
            return
        if tab.state.dirty:
            answer = messagebox.askyesnocancel("关闭文档",
                f"{tab.title()} 有未保存的修改，是否保存？", parent=self.root)
            if answer is None:
                return
            if answer and not self.save_tab(tab):
                return
        self.notebook.forget(tab.frame)
        self.tabs.remove(tab)
        tab.frame.destroy()
        if not self.tabs:
            self.new_file()
        else:
            self._on_tab_changed()

    def _on_outline_selected(self, _event=None):
        tab = self.current_tab()
        if not tab:
            return
        selected = self.outline.selection()
        if not selected:
            return
        values = self.outline.item(selected[0], "values")
        if not values:
            return
        line = int(values[0])
        tab.editor.mark_set(tk.INSERT, f"{line}.0")
        tab.editor.see(f"{line}.0")
        tab.editor.focus_set()

    def update_outline(self, tab):
        if tab is not self.current_tab():
            return
        self.outline.delete(*self.outline.get_children())
        stack = {}
        for token in self.parser.parse(tab.text())["tokens"]:
            if token.type != "heading_open" or not token.map:
                continue
            level = int(token.tag[1])
            line = token.map[0] + 1
            title = ""
            # The inline token immediately follows heading_open in markdown-it.
            # Re-parse index-based traversal to retain the heading's inline text.
            tokens = self.parser.parse(tab.text())["tokens"]
            try:
                idx = tokens.index(token)
                if idx + 1 < len(tokens):
                    title = tokens[idx + 1].content.strip()
            except (ValueError, IndexError):
                pass
            title = title or f"（第 {line} 行标题）"
            parent = ""
            for prior_level in range(level - 1, 0, -1):
                if prior_level in stack:
                    parent = stack[prior_level]
                    break
            node = self.outline.insert(parent, "end",
                text=("　" * (level - 1)) + title,
                values=(line,), open=True)
            stack[level] = node
            for deeper in list(stack):
                if deeper > level:
                    del stack[deeper]

    def refresh_current_outline(self):
        tab = self.current_tab()
        if tab:
            self.update_outline(tab)

    def update_status(self):
        tab = self.current_tab()
        if not tab:
            return
        try:
            row, col = tab.editor.index(tk.INSERT).split(".")
            text = tab.text()
            word_count = len(re.findall(r"\\S+", text))
            self.position_var.set(
                f"行 {row}，列 {int(col)+1}  |  字符 {len(text)}  |  词数 {word_count}"
            )
        except Exception:
            pass

    def update_asset_info(self, tab):
        if tab.state.path:
            folder = tab.state.path.parent / "assets"
            count = sum(1 for p in folder.iterdir() if p.is_file()) if folder.exists() else 0
            self.asset_info.configure(text=f"{folder}\n图片/文件：{count}")
        else:
            self.asset_info.configure(text="请先保存文档，再插入图片以创建 assets 文件夹")

    def current_editor_action(self, method):
        tab = self.current_tab()
        if tab:
            try:
                getattr(tab.editor, method)()
            except tk.TclError:
                pass

    def wrap_current(self, before, after):
        tab = self.current_tab()
        if tab:
            tab._wrap(before, after)

    def change_zoom(self, delta):
        self.zoom = max(8, min(24, self.zoom + delta))
        for tab in self.tabs:
            tab.zoom = self.zoom
            tab.editor.configure(font=("Consolas", self.zoom))
            tab._configure_tags()
            tab.gutter.redraw()

    # -- file operations -----------------------------------------------------

    def open_dialog(self):
        paths = filedialog.askopenfilenames(
            title="打开 Markdown 文件",
            filetypes=[("Markdown", "*.md *.markdown *.mdown *.mkd"),
                       ("文本文件", "*.txt"), ("所有文件", "*.*")]
        )
        for path in paths:
            self.open_file(path)

    def open_file(self, path):
        path = Path(path).resolve()
        for tab in self.tabs:
            if tab.state.path and tab.state.path.resolve() == path:
                self.notebook.select(tab.frame)
                return
        try:
            parsed = self.parser.read_file(path)
            tab = self.new_file(parsed["source"], path)
            tab.editor.edit_modified(False)
            tab.mark_dirty(False)
            tab.highlight()
            tab.refresh_outline()
            tab.refresh_preview()
            self.update_asset_info(tab)
        except Exception as exc:
            messagebox.showerror("打开失败", str(exc), parent=self.root)

    def save_tab(self, tab):
        if tab.state.path is None:
            return self.save_tab_as(tab)
        try:
            self.serializer.write_markdown(tab.text(), tab.state.path)
            tab.mark_dirty(False)
            tab.editor.edit_modified(False)
            self.update_asset_info(tab)
            return True
        except Exception as exc:
            messagebox.showerror("保存失败", str(exc), parent=self.root)
            return False

    def save_current(self):
        tab = self.current_tab()
        return self.save_tab(tab) if tab else False

    def save_tab_as(self, tab):
        path = filedialog.asksaveasfilename(
            title="另存为 Markdown", defaultextension=".md",
            filetypes=[("Markdown", "*.md"), ("所有文件", "*.*")]
        )
        if not path:
            return False
        tab.state.path = Path(path).resolve()
        if self.save_tab(tab):
            self.update_tab_label(tab)
            self.update_asset_info(tab)
            tab.refresh_preview()
            return True
        return False

    def save_as(self):
        tab = self.current_tab()
        return self.save_tab_as(tab) if tab else False

    def save_all(self):
        for tab in list(self.tabs):
            if tab.state.dirty and not self.save_tab(tab):
                return False
        return True

    def export_html(self):
        tab = self.current_tab()
        if not tab:
            return
        path = filedialog.asksaveasfilename(
            title="导出 HTML", defaultextension=".html",
            filetypes=[("HTML", "*.html"), ("所有文件", "*.*")]
        )
        if not path:
            return
        base = tab.state.path.parent if tab.state.path else Path.cwd()
        try:
            self.serializer.write_html(tab.text(), path, Path(path).stem, base)
            messagebox.showinfo("导出完成", f"HTML 已导出：\n{path}")
        except Exception as exc:
            messagebox.showerror("导出失败", str(exc))

    def refresh_current_preview(self):
        tab = self.current_tab()
        if tab:
            tab.refresh_preview()

    def browser_preview(self):
        tab = self.current_tab()
        if not tab:
            return
        base = tab.state.path.parent if tab.state.path else Path.cwd()
        document = self.serializer.to_html(tab.text(), tab.title(), base)
        fd, temp_path = tempfile.mkstemp(prefix="markdown_studio_", suffix=".html")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(document)
        webbrowser.open(Path(temp_path).as_uri())

    # -- image manager -------------------------------------------------------

    def _ensure_saved_for_assets(self, tab):
        if tab.state.path is None:
            messagebox.showinfo(
                "需要先保存文档",
                "图片将复制到 Markdown 文档旁边的 assets 文件夹。\n请先保存当前 Markdown 文档，再插入图片。",
                parent=self.root
            )
            if not self.save_tab_as(tab):
                return False
        return True

    @staticmethod
    def _unique_destination(folder: Path, filename: str):
        folder.mkdir(parents=True, exist_ok=True)
        source = Path(filename)
        stem, suffix = source.stem, source.suffix.lower()
        candidate = folder / (re.sub(r"[^\w\-.一-龥]", "_", stem) + suffix)
        index = 1
        while candidate.exists():
            candidate = folder / f"{stem}_{index}{suffix}"
            index += 1
        return candidate

    def insert_image_file(self, source_path, tab=None):
        tab = tab or self.current_tab()
        if not tab:
            return
        source = Path(source_path)
        if not source.exists() or source.suffix.lower() not in IMAGE_EXTENSIONS:
            messagebox.showwarning("不支持的文件", "请选择常见图片文件。")
            return
        if not self._ensure_saved_for_assets(tab):
            return
        assets = tab.state.path.parent / "assets"
        destination = self._unique_destination(assets, source.name)
        try:
            shutil.copy2(source, destination)
            relative = Path("assets") / destination.name
            markdown = f"![{source.stem}]({relative.as_posix()})"
            tab.editor.insert(tk.INSERT, markdown)
            tab.editor.focus_set()
            tab.refresh_preview()
            self.update_asset_info(tab)
            self.status_var.set(f"图片已复制到：{relative.as_posix()}")
        except Exception as exc:
            messagebox.showerror("图片插入失败", str(exc))

    def choose_image(self):
        tab = self.current_tab()
        if not tab:
            return
        path = filedialog.askopenfilename(
            title="选择要插入的图片",
            filetypes=[("图片", "*.png *.jpg *.jpeg *.gif *.bmp *.webp *.tif *.tiff"),
                       ("所有文件", "*.*")]
        )
        if path:
            self.insert_image_file(path, tab)

    def paste_clipboard_image(self):
        tab = self.current_tab()
        if not tab:
            return
        if ImageGrab is None:
            messagebox.showinfo(
                "需要 Pillow",
                "剪贴板图片粘贴需要 Pillow。\n执行：python -m pip install pillow"
            )
            return
        if not self._ensure_saved_for_assets(tab):
            return
        try:
            image = None
            if os.name == "nt" and win32clipboard:
                win32clipboard.OpenClipboard()
                try:
                    if win32clipboard.IsClipboardFormatAvailable(win32con.CF_DIB):
                        dib = win32clipboard.GetClipboardData(win32con.CF_DIB)
                        import io
                        # CF_DIB contains a DIB header and pixel data; Pillow can read BMP
                        # when a BMP file header is prepended.
                        image = Image.open(io.BytesIO(b"BM" + b"\x00\x00\x00\x00" +
                            b"\x00\x00" + len(dib).to_bytes(4, "little") + dib))
                        image.load()
                finally:
                    win32clipboard.CloseClipboard()
            if image is None:
                grabbed = ImageGrab.grabclipboard()
                if isinstance(grabbed, Image.Image):
                    image = grabbed
                elif isinstance(grabbed, list) and grabbed:
                    first = Path(grabbed[0])
                    if first.suffix.lower() in IMAGE_EXTENSIONS:
                        self.insert_image_file(first, tab)
                        return
            if image is None:
                messagebox.showinfo("剪贴板为空", "剪贴板中没有检测到图片。")
                return
            assets = tab.state.path.parent / "assets"
            assets.mkdir(parents=True, exist_ok=True)
            destination = self._unique_destination(assets, "clipboard_image.png")
            image.convert("RGBA").save(destination, "PNG")
            relative = Path("assets") / destination.name
            tab.editor.insert(tk.INSERT, f"![剪贴板图片]({relative.as_posix()})")
            tab.refresh_preview()
            self.update_asset_info(tab)
            self.status_var.set(f"剪贴板图片已保存：{relative.as_posix()}")
        except Exception as exc:
            messagebox.showerror(
                "粘贴图片失败",
                f"{exc}\n\nWindows 剪贴板图片功能建议安装：\npython -m pip install pillow pywin32"
            )

    def open_assets_folder(self):
        tab = self.current_tab()
        if not tab:
            return
        if tab.state.path is None:
            messagebox.showinfo("提示", "请先保存 Markdown 文档。")
            return
        folder = tab.state.path.parent / "assets"
        folder.mkdir(exist_ok=True)
        try:
            if os.name == "nt":
                os.startfile(folder)
            elif sys.platform == "darwin":
                import subprocess
                subprocess.Popen(["open", str(folder)])
            else:
                import subprocess
                subprocess.Popen(["xdg-open", str(folder)])
        except Exception as exc:
            messagebox.showerror("无法打开文件夹", str(exc))

    # -- find / replace ------------------------------------------------------

    def show_find(self):
        tab = self.current_tab()
        if not tab:
            return
        win = tk.Toplevel(self.root)
        win.title("查找与替换")
        win.transient(self.root)
        win.resizable(False, False)
        ttk.Label(win, text="查找：").grid(row=0, column=0, padx=8, pady=8)
        find_entry = ttk.Entry(win, width=32)
        find_entry.grid(row=0, column=1, padx=8, pady=8)
        ttk.Label(win, text="替换为：").grid(row=1, column=0, padx=8, pady=5)
        replace_entry = ttk.Entry(win, width=32)
        replace_entry.grid(row=1, column=1, padx=8, pady=5)
        find_entry.focus_set()

        def find_next():
            query = find_entry.get()
            if not query:
                return
            start = tab.editor.index(tk.INSERT)
            found = tab.editor.search(query, start, stopindex=tk.END, nocase=True)
            if not found:
                found = tab.editor.search(query, "1.0", stopindex=tk.END, nocase=True)
            tab.editor.tag_remove("find_match", "1.0", tk.END)
            if found:
                end = f"{found}+{len(query)}c"
                tab.editor.tag_add("find_match", found, end)
                tab.editor.tag_config("find_match", background="#ffe58f")
                tab.editor.mark_set(tk.INSERT, end)
                tab.editor.see(found)
                tab.editor.focus_set()

        def replace_one():
            try:
                start, end = tab.editor.index("sel.first"), tab.editor.index("sel.last")
                if tab.editor.get(start, end).lower() == find_entry.get().lower():
                    tab.editor.delete(start, end)
                    tab.editor.insert(start, replace_entry.get())
            except tk.TclError:
                pass
            find_next()

        def replace_all():
            old = find_entry.get()
            if not old:
                return
            text = tab.text()
            count = text.count(old)
            if count:
                tab.editor.delete("1.0", tk.END)
                tab.editor.insert("1.0", text.replace(old, replace_entry.get()))
            self.status_var.set(f"已替换 {count} 处")

        buttons = ttk.Frame(win)
        buttons.grid(row=2, column=0, columnspan=2, pady=8)
        ttk.Button(buttons, text="查找下一个", command=find_next).pack(side=tk.LEFT, padx=4)
        ttk.Button(buttons, text="替换", command=replace_one).pack(side=tk.LEFT, padx=4)
        ttk.Button(buttons, text="全部替换", command=replace_all).pack(side=tk.LEFT, padx=4)
        find_entry.bind("<Return>", lambda _e: find_next())

    # -- close / help --------------------------------------------------------

    def on_close(self):
        dirty = [tab for tab in self.tabs if tab.state.dirty]
        for tab in dirty:
            self.notebook.select(tab.frame)
            answer = messagebox.askyesnocancel(
                "退出前保存",
                f"{tab.title()} 有未保存的修改，是否保存？",
                parent=self.root
            )
            if answer is None:
                return
            if answer and not self.save_tab(tab):
                return
        self.root.destroy()

    def show_shortcuts(self):
        messagebox.showinfo(
            "快捷键",
            "Ctrl+N 新建标签页\nCtrl+O 打开文件\nCtrl+S 保存当前\n"
            "Ctrl+Shift+S 另存为\nCtrl+W 关闭当前标签页\n"
            "Ctrl+H 查找替换\nCtrl+B 粗体（编辑区）\nCtrl+I 斜体（编辑区）\n"
            "Ctrl+K 插入链接（编辑区）\nCtrl+Shift+I 插入图片\n"
            "Ctrl+Shift+V 粘贴剪贴板图片\nF5 刷新预览\n"
            "点击左侧大纲标题跳转到对应行。\n"
            "右键标签页可关闭或保存。"
        )

    def show_about(self):
        extras = []
        if not HtmlFrame:
            extras.append("未安装 tkinterweb：预览使用文本降级模式")
        if not ImageGrab:
            extras.append("未安装 Pillow：无法粘贴剪贴板图片")
        if not DND_FILES:
            extras.append("未安装 tkinterdnd2：无法拖放文件")
        messagebox.showinfo(
            "关于",
            f"{APP_NAME} {APP_VERSION}\nPython + Tkinter + markdown-it-py\n\n"
            "新增：文档大纲、多标签页、图片资源管理。\n\n"
            + ("\n".join(extras) if extras else "可选组件均已安装。")
        )


def main():
    if MarkdownIt is None:
        root = tk.Tk()
        root.withdraw()
        messagebox.showerror(
            "缺少依赖",
            "请先执行：\npython -m pip install markdown-it-py tkinterweb pillow"
        )
        root.destroy()
        return
    root = tk.Tk()
    MarkdownEditorApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
