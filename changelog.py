"""
changelog.py - the version history shown in the app (About -> Changelog).

This is the single source for the version number and release date. To publish a new version,
add an entry at the TOP of CHANGELOG (newest first), then tag the release on GitHub (v1.0.1 ...).

Each entry:
    "version": "X.Y.Z",
    "date":    "YYYY-MM-DD",                      # ISO date of the release
    "title":   {"en": "...", "zh": "..."},        # short headline (optional)
    "changes": {"en": ["...", ...], "zh": ["...", ...]},   # one line per change
A language without text falls back to English.
"""

from __future__ import annotations

from typing import Dict, List

PER_PAGE = 1   # versions per page in the Changelog window

CHANGELOG: List[dict] = [
    {
        "version": "1.0.5",
        "date": "2026-12-24",
        "title": {"en": "Several best shots, Settings and graphics card support",
                  "zh": "多张最佳照片、设置和显卡支持"},
        "changes": {
            "en": [
                "Mark two or more photos of a group as best shot to keep them all, for example when Loose "
                "similarity puts different photos in one group.",
                "Unmark a best shot at any time, in the list or in the large preview. Each group keeps at least one.",
                "Much better face check: a new AI face model, running on your computer, tells closed eyes, puckered "
                "lips, smiles and where people look far more reliably. It replaces the old eye and smile detectors, "
                "which often took closed eyes for open ones.",
                "Best shot with several people: larger people now count more. The photo where most of the large "
                "people look at the camera with eyes open wins, then smiles decide; small faces in the background "
                "only break ties.",
                "Reset button on a group: goes back to the best shot chosen by the app.",
                "Photos with nothing similar are now marked as best shot too.",
                "The Remove tick box and \"Set as best\" are replaced by a single mark / unmark button.",
                "Redesigned drop-down menus for the clean-up action and the language, with icons and short "
                "explanations.",
                "New Settings page: use an Nvidia, AMD or Intel graphics card (through OpenCL) for the face search. "
                "Auto, the default, uses the card only if it is faster.",
                "Faster scanning: quicker face search, and more photos analysed at once on processors with "
                "more than 8 threads.",
                "Windows now fit smaller screens and Windows display scaling. The Changelog, About and Settings "
                "windows can be resized and scroll when needed, and so does the sidebar.",
            ],
            "zh": [
                "可将同一组中的两张或多张照片标为最佳照片，全部保留，适用于「宽松」模式把不同照片归为一组的情况。",
                "可随时在列表或大图预览中取消最佳标记；每组至少保留一张。",
                "人脸判断大幅改进：全新的 AI 人脸模型在你的电脑上运行，能更可靠地识别闭眼、噘嘴、微笑和视线方向，取代经常把闭眼误判为睁眼的旧检测器。",
                "多人照片的最佳选择：画面中较大的人物权重更高。优先选择大多数主要人物看向镜头并睁眼的照片，其次比较微笑；背景中的小人脸仅在其他条件相当时起作用。",
                "照片组新增「重置」按钮：恢复为应用自动选择的最佳照片。",
                "没有相似照片的照片现在也标为最佳照片。",
                "「删除」勾选框和「设为最佳」按钮合并为一个标记 / 取消按钮。",
                "重新设计清理方式和语言下拉菜单，加入图标和简短说明。",
                "新增「设置」页面：可使用 Nvidia、AMD 或 Intel 显卡（通过 OpenCL）搜索人脸。默认为「自动」，仅在显卡更快时使用。",
                "扫描更快：加快人脸搜索，并在超过 8 线程的处理器上同时分析更多照片。",
                "窗口现在适应较小的屏幕和 Windows 显示缩放。更新日志、「关于」和「设置」窗口可调整大小，并在需要时滚动；侧边栏也可滚动。",
            ],
        },
    },
    {
        "version": "1.0.1",
        "date": "2026-12-20",
        "title": {"en": "Smarter best-shot choice, About and Changelog",
                  "zh": "更聪明的最佳照片选择、「关于」和更新日志"},
        "changes": {
            "en": [
                "New best-shot order: 1) the sharpest, clearest photo; 2) with people: complete, uncovered faces "
                "looking at the camera with eyes open, then smiling; 3) everything else (exposure, composition, "
                "resolution ...).",
                "Faces covered by a mask, a hand or an object no longer win: the mouth and chin must be visible.",
                "A smile now counts more when choosing between otherwise equal photos.",
                "A noticeably blurrier photo can no longer win because of other qualities; sharpness differences "
                "too small to see count as equal.",
                "More reliable eyes-open check: two detections of the same eye no longer count as both eyes open.",
                "The best shot can now also show \"face not covered\" and \"looking at the camera\" as reasons.",
                "New About window (About button at the bottom of the sidebar) with the version, release date "
                "and author.",
                "New Changelog page in the About window, one version per page.",
                "The author credit moved from the sidebar and the title bar into the About window.",
            ],
            "zh": [
                "新的最佳照片选择顺序：1）最清晰的照片；2）有人物时，优先面部完整无遮挡、看向镜头且睁眼，"
                "其次是微笑；3）其余因素（曝光、构图、分辨率等）。",
                "被口罩、手或物体遮挡的面部不会再被选为最佳：嘴巴和下巴必须可见。",
                "在其他条件相同的照片之间，微笑的权重更高。",
                "明显更模糊的照片不会再因其他优点而胜出；肉眼看不出的清晰度差异视为相同。",
                "睁眼检测更可靠：同一只眼睛被检测两次不再算作双眼睁开。",
                "最佳照片的入选原因新增「面部无遮挡」和「看向镜头」。",
                "新增「关于」窗口（侧栏底部的「关于」按钮），显示版本、发布日期和作者。",
                "「关于」窗口中新增更新日志页面，每页显示一个版本。",
                "作者署名从侧栏和标题栏移至「关于」窗口。",
            ],
        },
    },
    {
        "version": "1.0.0",
        "date": "2026-12-19",
        "title": {"en": "First release", "zh": "首次发布"},
        "changes": {
            "en": [
                "Scans folders of JPG, PNG and HEIC photos and groups duplicates, near-duplicates and burst shots.",
                "Picks the best shot of each group by sharpness, exposure, faces (sharp, eyes open, smiling), "
                "composition and resolution, and shows why it won.",
                "Review gallery: the best shot is marked green and duplicates red. Untick any duplicate to keep "
                "it, or set another photo as the best.",
                "Large preview with Back / Next to step through every photo of a group.",
                "Strict (default), Normal and Loose similarity levels. Changing the level regroups the same "
                "folder in about a second.",
                "Safe clean-up: move duplicates to a _Duplicates folder (default), send them to the Recycle Bin, "
                "or delete them permanently. A CSV report is saved.",
                "Stays smooth with large libraries: photos load a couple of pages at a time, with a page bar "
                "and PageUp / PageDown / Home / End keys.",
                "English and 简体中文 interface, and light and dark mode.",
            ],
            "zh": [
                "扫描 JPG、PNG 和 HEIC 照片文件夹，并将重复、近似重复和连拍照片归为一组。",
                "按清晰度、曝光、人脸（清晰、睁眼、微笑）、构图和分辨率为每组挑选最佳照片，并说明入选原因。",
                "审阅画廊：最佳照片标为绿色，重复照片标为红色。可取消勾选以保留某张重复照片，或将其他照片设为最佳。",
                "大图预览，可用「上一张 / 下一张」浏览同组的所有照片。",
                "严格（默认）、标准、宽松三种相似程度。更改后约一秒内即可对同一文件夹重新归类。",
                "安全清理：将重复照片移动到 _Duplicates 文件夹（默认）、放入回收站或永久删除，并保存 CSV 报告。",
                "大量照片依然流畅：每次只载入相邻的几页，并提供页码栏及 PageUp / PageDown / Home / End 键。",
                "支持英文和简体中文界面，以及浅色和深色模式。",
            ],
        },
    },
]

LATEST: dict = CHANGELOG[0]

_MONTHS_EN = ["January", "February", "March", "April", "May", "June", "July", "August", "September",
              "October", "November", "December"]


def format_date(iso: str, lang: str) -> str:
    """'2026-12-19' -> '19 December 2026' (English) / '2026年12月19日' (Chinese)."""
    try:
        y, m, d = (int(x) for x in iso.split("-"))
        if lang == "zh":
            return f"{y}年{m}月{d}日"
        return f"{d} {_MONTHS_EN[m - 1]} {y}"
    except Exception:
        return iso


def pick(texts: Dict[str, object], lang: str):
    """Text for a language, falling back to English."""
    return texts.get(lang) or texts.get("en") or ""
