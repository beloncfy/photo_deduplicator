"""
i18n.py - interface languages for Photo Deduplicator (English, Simplified Chinese).

    from i18n import tr, trn
    tr("btn.scan")                     -> "Scan photos" / "扫描照片"
    tr("title.groups", n=5)            -> text with {n} filled in
    trn("btn.remove_n", 1, size="2 MB")-> uses the "<key>_one" text when n == 1 (English singular)
    tr("=any text")                    -> "any text" (a literal, e.g. an error message)

To add a language: add its name to LANGUAGES and a dictionary to STRINGS with the same keys.
The chosen language is remembered in settings.json next to the scan cache.
"""

from __future__ import annotations

import locale
from typing import Dict, Optional

import settings

LANGUAGES: Dict[str, str] = {"en": "English", "zh": "简体中文"}   # code -> name shown in the drop-down
DEFAULT_LANGUAGE = "en"
_current = DEFAULT_LANGUAGE


def get_language() -> str:
    return _current


def set_language(code: str) -> None:
    global _current
    _current = code if code in STRINGS else DEFAULT_LANGUAGE


def tr(key: str, **kw) -> str:
    if key.startswith("="):
        return key[1:]
    text = STRINGS.get(_current, {}).get(key)
    if text is None:
        text = STRINGS[DEFAULT_LANGUAGE].get(key, key)
    try:
        return text.format(**kw) if kw else text
    except (KeyError, IndexError):
        return text


def trn(key: str, n: int, **kw) -> str:
    """Like tr(), but picks '<key>_one' for a count of exactly 1 when the language has it."""
    if n == 1 and f"{key}_one" in STRINGS.get(_current, {}):
        return tr(f"{key}_one", n=n, **kw)
    return tr(key, n=n, **kw)


# ---- remembering the choice ---------------------------------------------------------------------
def save_language(code: str) -> None:
    settings.save(language=code)


def initial_language() -> str:
    """Saved choice first; otherwise Chinese if the computer's language is Chinese, else English."""
    saved: Optional[str] = settings.load().get("language")
    if saved in STRINGS:
        return saved
    try:
        loc = (locale.getdefaultlocale()[0] or "").lower()
    except Exception:
        loc = ""
    return "zh" if loc.startswith("zh") else DEFAULT_LANGUAGE


# ---- texts --------------------------------------------------------------------------------------
STRINGS: Dict[str, Dict[str, str]] = {
    "en": {
        "app.name": "Photo Deduplicator",
        "app.tagline": "Keep the best photo. Remove the rest.",
        # sidebar
        "step1": "Choose a folder",
        "step2": "How similar?",
        "step3": "Clean up",
        "btn.folder": "Choose folder…",
        "folder.none": "No folder selected",
        "folder.dialog": "Choose a photo folder",
        "sw.sub": "Include subfolders",
        "level.strict": "Strict",
        "level.normal": "Normal",
        "level.loose": "Loose",
        "level.hint.strict": "Only exact or near-identical copies.",
        "level.hint.normal": "Copies, resized and re-saved versions, small exposure changes.",
        "level.hint.loose": "Also burst shots with small pose or framing changes.",
        "btn.scan": "Scan photos",
        "btn.cancel": "Cancel scan",
        "action.label": "Duplicates will be",
        "action.move": "Moved to {folder} folder",
        "action.recycle": "Sent to Recycle Bin",
        "action.delete": "Deleted permanently",
        "btn.remove": "Remove duplicates",
        "btn.remove_n": "Remove {n} duplicates  ·  {size}",
        "btn.remove_n_one": "Remove 1 duplicate  ·  {size}",
        "dark": "Dark mode",
        # about window
        "about.button": "About",
        "set.button": "Settings",
        "set.title": "Settings",
        "set.gpu": "Graphics card",
        "set.gpu.text": "Can speed up the search for faces. Opening the photos always uses the processor, "
                        "so HEIC photos gain little.",
        "set.found": "Found: {name}",
        "set.notfound": "No supported graphics card found on this computer.",
        "set.auto": "Auto (recommended)",
        "set.auto.d": "Tests your card and uses it only if it is faster",
        "set.nvidia": "Nvidia",
        "set.nvidia.d": "GeForce, RTX and Quadro cards, through OpenCL",
        "set.amd": "AMD",
        "set.amd.d": "Radeon cards, through OpenCL",
        "set.opencl": "Any OpenCL card",
        "set.opencl.d": "The best card found, including Intel graphics",
        "set.off": "Off",
        "set.off.d": "Processor only",
        "set.missing": "Not found on this computer",
        "set.restart": "Restart the app to switch to {name}.",
        "set.crashed": "The graphics card was switched off because the app closed unexpectedly while testing it. "
                       "Updating the graphics driver may help.",
        "set.last.gpu": "Last scan: {name}",
        "set.last.cpu": "Last scan: processor ({why})",
        "set.why.off": "graphics card is off",
        "set.why.missing": "no matching card",
        "set.why.restart": "restart needed",
        "set.why.few": "only a few new photos",
        "set.why.slower": "faster than the card",
        "set.why.failed": "the card reported a problem",
        "prog.gpu": "Checking the graphics card…",
        "group.reset": "Reset",
        "about.released": "Released {date}",
        "about.changelog": "Changelog",
        "cl.title": "Changelog",
        "cl.subtitle": "What changed in each version",
        "cl.version": "Version {v}",
        "cl.latest": "Latest",
        "cl.hint": "←  →  switch page   ·   ↑  ↓  scroll   ·   Esc  close",
        "about.title": "About {name}",
        "about.version": "Version {v}",
        "about.created": "Created by {author}",
        "about.desc": "Finds duplicate and near-duplicate photos and keeps the best shot of each group. "
                      "It runs entirely on your computer; your photos are never uploaded.",
        "about.built": "Built with {libs}",
        "about.copyright": "© {year} {author}",
        "about.github": "View on GitHub",
        "about.close": "Close",
        # main area
        "header.review": "Review",
        "title.groups": "{n} groups of similar photos",
        "title.groups_one": "1 group of similar photos",
        "title.none": "No duplicates found",
        "stat.photos": "Photos scanned",
        "stat.groups": "Similar groups",
        "stat.remove": "Duplicates to remove",
        "stat.space": "Space to free",
        "empty.start.title": "Find your best shots",
        "empty.start.text": "Choose a folder on the left and press  Scan photos.\n"
                            "The best photo of every group is marked green, duplicates red.\n\n"
                            "Tip: mouse wheel, PageUp / PageDown and Home / End scroll the list.",
        "empty.scanning.title": "Scanning…",
        "empty.scanning.text": "Checking sharpness, exposure, faces and composition of every photo.",
        "empty.regroup.title": "Regrouping…",
        "empty.regroup.text": "Using “{level}” similarity with the saved analysis.",
        "empty.cancelled.title": "Scan cancelled",
        "empty.cancelled.text": "Press  Scan photos  to continue where you left off.",
        "empty.nophotos.title": "No photos found",
        "empty.nophotos.text": "This folder has no JPG, PNG or HEIC photos.\n"
                               "Tick  Include subfolders  to search inside folders too.",
        # status line and banners
        "status.starting": "Starting…",
        "status.cancelling": "Cancelling…",
        "status.cancelled": "Scan cancelled.",
        "status.error": "Something went wrong.",
        "status.progress": "{k} of {n}  ·  {msg}",
        "status.done": "Done. {n} photos scanned.",
        "status.done_one": "Done. 1 photo scanned.",
        "status.failed": "Unreadable files skipped: {f}.",
        "status.removing": "Removing duplicates…",
        "status.cleanup_done": "Clean-up finished.",
        "prog.found": "Found {n} photos",
        "prog.cached": "{cached} photos loaded from the saved analysis, analysing {todo}…",
        "prog.grouping": "Grouping similar photos…",
        "banner.choose_folder": "Choose a photo folder first.",
        "banner.removed": "✓  {n} duplicates {verb} ({size}). All best shots were kept.",
        "banner.removed_one": "✓  1 duplicate {verb} ({size}). All best shots were kept.",
        "banner.errors": "{n} could not be removed:  {list}",
        "verb.move": "moved to “{folder}”",
        "verb.recycle": "sent to the Recycle Bin",
        "verb.delete": "deleted",
        # page bar
        "pager.range": "Photos {a}–{b} of {total}",
        "pager.loaded_many": "Pages {lo}–{hi} loaded",
        "pager.loaded_one": "Page {lo} loaded",
        "list.end": "—  end of list  —",
        # gallery cards and tiles
        "group.title": "Group {n}",
        "group.sub": "{total} similar photos",
        "group.sub.rm": "  ·  removing {n}",
        "group.sub.keep": "  ·  keeping {n}",
        "unique.title": "Unique photos",
        "unique.sub": "no similar photo found  ·  always kept  ·  {a}–{b} of {total}",
        "failed.title": "Unreadable files ({n})",
        "failed.sub": "skipped and left untouched",
        "badge.best": "BEST SHOT",
        "badge.remove": "REMOVE",
        "tile.score": "Score {s}",
        "tile.best_overall": "best overall",
        "tile.nopreview": "no preview",
        "tile.markbest": "★  Mark as best",
        "tile.unmark": "Unmark best",
        "tile.unique": "no similar photo",
        "pv.markbest": "★  Mark as best shot",
        "pv.unmark": "Unmark best shot",
        "action.desc.move": "Safest. Nothing is deleted.",
        "action.desc.recycle": "You can restore them later.",
        "action.desc.delete": "This cannot be undone.",
        "reason.sep": ", ",
        "reason.sharpness": "sharp",
        "reason.subject_sharpness": "subject in focus",
        "reason.exposure": "good exposure",
        "reason.contrast": "contrast",
        "reason.noise": "low noise",
        "reason.composition": "composition",
        "reason.resolution": "resolution",
        "reason.filesize": "detail/quality",
        "reason.original_name": "original file",
        "reason.eyes_open": "eyes open",
        "reason.looking": "looking at the camera",
        "reason.face_visible": "face not covered",
        "reason.smile": "smiling",
        "reason.face_sharpness": "faces sharp",
        "reason.face_count": "all faces visible",
        "reason.face_not_cut": "faces not cut off",
        "reason.manual": "chosen by you",
        # large preview
        "pv.title": "{file}  —  {app}",
        "pv.pos": "Group {g}   ·   photo {i} of {n}",
        "pv.unique": "Unique photo",
        "pv.tag.best": "★  BEST SHOT",
        "pv.tag.remove": "DUPLICATE · will be removed",
        "pv.viewer": "Open in photo viewer",
        "pv.close": "Close",
        "pv.hint": "←  →  switch photo   ·   Esc  close",
        "pv.hint1": "Esc  close",
        "pv.cannot": "Cannot display this photo\n{e}",
        "pv.sharp": "sharpness {s}",
        "pv.faces": "faces {n}",
        # confirmation dialog
        "confirm.title": "Remove {n} duplicates?",
        "confirm.title_one": "Remove 1 duplicate?",
        "confirm.msg.move": "{n} photos ({size}) will be moved into the “{folder}” folder inside your photo "
                            "folder. Nothing is deleted.\n\nAll best shots are kept.",
        "confirm.msg.move_one": "1 photo ({size}) will be moved into the “{folder}” folder inside your photo "
                                "folder. Nothing is deleted.\n\nAll best shots are kept.",
        "confirm.msg.recycle": "{n} photos ({size}) will be sent to the Recycle Bin. You can restore them from "
                               "there.\n\nAll best shots are kept.",
        "confirm.msg.recycle_one": "1 photo ({size}) will be sent to the Recycle Bin. You can restore it from "
                                   "there.\n\nAll best shots are kept.",
        "confirm.msg.delete": "{n} photos ({size}) will be permanently deleted. This cannot be undone.\n\n"
                              "All best shots are kept.",
        "confirm.msg.delete_one": "1 photo ({size}) will be permanently deleted. This cannot be undone.\n\n"
                                  "All best shots are kept.",
        "confirm.ok": "Remove {n} photos",
        "confirm.ok_one": "Remove 1 photo",
        "confirm.cancel": "Cancel",
    },
    "zh": {
        "app.name": "照片去重工具",
        "app.tagline": "保留最佳照片，清除其余重复。",
        "step1": "选择文件夹",
        "step2": "相似程度",
        "step3": "清理",
        "btn.folder": "选择文件夹…",
        "folder.none": "尚未选择文件夹",
        "folder.dialog": "选择照片文件夹",
        "sw.sub": "包含子文件夹",
        "level.strict": "严格",
        "level.normal": "标准",
        "level.loose": "宽松",
        "level.hint.strict": "仅限完全相同或几乎相同的副本。",
        "level.hint.normal": "副本、缩放或重存版本，轻微曝光差异。",
        "level.hint.loose": "还包括姿势或取景略有变化的连拍照片。",
        "btn.scan": "扫描照片",
        "btn.cancel": "取消扫描",
        "action.label": "重复照片将被",
        "action.move": "移动到 {folder} 文件夹",
        "action.recycle": "放入回收站",
        "action.delete": "永久删除",
        "btn.remove": "删除重复照片",
        "btn.remove_n": "删除 {n} 张重复照片  ·  {size}",
        "dark": "深色模式",
        "about.button": "关于",
        "set.button": "设置",
        "set.title": "设置",
        "set.gpu": "显卡",
        "set.gpu.text": "可加快人脸搜索。打开照片始终使用处理器，因此提升有限。",
        "set.found": "已找到：{name}",
        "set.notfound": "此电脑上未找到支持的显卡。",
        "set.auto": "自动（推荐）",
        "set.auto.d": "测试显卡，仅在更快时使用",
        "set.nvidia": "Nvidia",
        "set.nvidia.d": "GeForce、RTX 和 Quadro 显卡，通过 OpenCL",
        "set.amd": "AMD",
        "set.amd.d": "Radeon 显卡，通过 OpenCL",
        "set.opencl": "任意 OpenCL 显卡",
        "set.opencl.d": "使用找到的最佳显卡，包括 Intel 显卡",
        "set.off": "关闭",
        "set.off.d": "仅使用处理器",
        "set.missing": "此电脑上未找到",
        "set.restart": "重新启动应用后将切换到 {name}。",
        "set.crashed": "测试显卡时应用意外关闭，因此已关闭显卡加速。更新显卡驱动可能会有帮助。",
        "set.last.gpu": "上次扫描：{name}",
        "set.last.cpu": "上次扫描：处理器（{why}）",
        "set.why.off": "显卡已关闭",
        "set.why.missing": "没有匹配的显卡",
        "set.why.restart": "需要重新启动",
        "set.why.few": "新照片很少",
        "set.why.slower": "比显卡更快",
        "set.why.failed": "显卡报告了问题",
        "prog.gpu": "正在检测显卡…",
        "group.reset": "重置",
        "about.released": "发布日期：{date}",
        "about.changelog": "更新日志",
        "cl.title": "更新日志",
        "cl.subtitle": "各版本的更新内容",
        "cl.version": "版本 {v}",
        "cl.latest": "最新",
        "cl.hint": "←  →  翻页   ·   ↑  ↓  滚动   ·   Esc  关闭",
        "about.title": "关于{name}",
        "about.version": "版本 {v}",
        "about.created": "作者：{author}",
        "about.desc": "查找重复和相似的照片，并保留每组中最好的一张。全部在你的电脑上运行，照片不会被上传。",
        "about.built": "基于 {libs} 构建",
        "about.copyright": "© {year} {author}",
        "about.github": "在 GitHub 上查看",
        "about.close": "关闭",
        "header.review": "审阅",
        "title.groups": "{n} 组相似照片",
        "title.none": "未发现重复照片",
        "stat.photos": "已扫描照片",
        "stat.groups": "相似组",
        "stat.remove": "待删除的重复照片",
        "stat.space": "可释放空间",
        "empty.start.title": "找出你的最佳照片",
        "empty.start.text": "在左侧选择文件夹，然后点击「扫描照片」。\n"
                            "每组中的最佳照片标为绿色，重复照片标为红色。\n\n"
                            "提示：可用鼠标滚轮、PageUp / PageDown 和 Home / End 浏览列表。",
        "empty.scanning.title": "正在扫描…",
        "empty.scanning.text": "正在检查每张照片的清晰度、曝光、人脸和构图。",
        "empty.regroup.title": "正在重新归类…",
        "empty.regroup.text": "使用已保存的分析结果，按“{level}”相似程度归类。",
        "empty.cancelled.title": "扫描已取消",
        "empty.cancelled.text": "点击「扫描照片」可从中断处继续。",
        "empty.nophotos.title": "未找到照片",
        "empty.nophotos.text": "此文件夹中没有 JPG、PNG 或 HEIC 照片。\n"
                               "可勾选「包含子文件夹」，同时搜索其中的子文件夹。",
        "status.starting": "正在开始…",
        "status.cancelling": "正在取消…",
        "status.cancelled": "扫描已取消。",
        "status.error": "出现问题。",
        "status.progress": "{k} / {n}  ·  {msg}",
        "status.done": "完成。已扫描 {n} 张照片。",
        "status.failed": "已跳过 {f} 个无法读取的文件。",
        "status.removing": "正在删除重复照片…",
        "status.cleanup_done": "清理完成。",
        "prog.found": "找到 {n} 张照片",
        "prog.cached": "已从保存的分析结果载入 {cached} 张，正在分析 {todo} 张…",
        "prog.grouping": "正在归类相似照片…",
        "banner.choose_folder": "请先选择照片文件夹。",
        "banner.removed": "✓  已将 {n} 张重复照片{verb}（{size}）。所有最佳照片均已保留。",
        "banner.errors": "有 {n} 张无法删除：{list}",
        "verb.move": "移动到“{folder}”",
        "verb.recycle": "放入回收站",
        "verb.delete": "永久删除",
        "pager.range": "第 {a}–{b} 张，共 {total} 张",
        "pager.loaded_many": "已载入第 {lo}–{hi} 页",
        "pager.loaded_one": "已载入第 {lo} 页",
        "list.end": "—  列表结束  —",
        "group.title": "第 {n} 组",
        "group.sub": "{total} 张相似照片",
        "group.sub.rm": "  ·  删除 {n} 张",
        "group.sub.keep": "  ·  保留 {n} 张",
        "unique.title": "独特照片",
        "unique.sub": "没有相似照片  ·  始终保留  ·  第 {a}–{b} 张，共 {total} 张",
        "failed.title": "无法读取的文件（{n}）",
        "failed.sub": "已跳过，原样保留",
        "badge.best": "最佳",
        "badge.remove": "删除",
        "tile.score": "评分 {s}",
        "tile.best_overall": "综合最佳",
        "tile.nopreview": "无预览",
        "tile.markbest": "★  设为最佳",
        "tile.unmark": "取消最佳",
        "tile.unique": "没有相似照片",
        "pv.markbest": "★  设为最佳照片",
        "pv.unmark": "取消最佳照片",
        "action.desc.move": "最安全，不删除任何文件。",
        "action.desc.recycle": "之后可以还原。",
        "action.desc.delete": "此操作无法撤销。",
        "reason.sep": "、",
        "reason.sharpness": "清晰",
        "reason.subject_sharpness": "主体对焦",
        "reason.exposure": "曝光良好",
        "reason.contrast": "对比度佳",
        "reason.noise": "噪点少",
        "reason.composition": "构图佳",
        "reason.resolution": "分辨率高",
        "reason.filesize": "细节丰富",
        "reason.original_name": "原始文件",
        "reason.eyes_open": "睁眼",
        "reason.looking": "看向镜头",
        "reason.face_visible": "面部无遮挡",
        "reason.smile": "微笑",
        "reason.face_sharpness": "人脸清晰",
        "reason.face_count": "人脸完整",
        "reason.face_not_cut": "人脸未被裁切",
        "reason.manual": "由你选定",
        "pv.title": "{file}  —  {app}",
        "pv.pos": "第 {g} 组   ·   第 {i} / {n} 张",
        "pv.unique": "独特照片",
        "pv.tag.best": "★  最佳照片",
        "pv.tag.remove": "重复 · 将被删除",
        "pv.viewer": "用照片查看器打开",
        "pv.close": "关闭",
        "pv.hint": "←  →  切换照片   ·   Esc  关闭",
        "pv.hint1": "Esc  关闭",
        "pv.cannot": "无法显示这张照片\n{e}",
        "pv.sharp": "清晰度 {s}",
        "pv.faces": "人脸 {n}",
        "confirm.title": "删除 {n} 张重复照片？",
        "confirm.msg.move": "{n} 张照片（{size}）将被移动到照片文件夹内的“{folder}”文件夹，不会删除任何文件。\n\n"
                            "所有最佳照片都会保留。",
        "confirm.msg.recycle": "{n} 张照片（{size}）将被放入回收站，你可以从回收站还原。\n\n所有最佳照片都会保留。",
        "confirm.msg.delete": "{n} 张照片（{size}）将被永久删除，此操作无法撤销。\n\n所有最佳照片都会保留。",
        "confirm.ok": "删除 {n} 张照片",
        "confirm.cancel": "取消",
    },
}
