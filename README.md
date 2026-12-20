# ◆ Photo Deduplicator

**Keep the best photo. Remove the rest.**

Photo Deduplicator is a Windows app that scans a folder of photos (JPG, PNG, HEIC/HEIF) and finds groups of duplicate, near-duplicate and burst shots. In every group it picks the **best shot** by sharpness, focus, exposure, faces and composition, then removes the other copies with one click.

Created by **[beloncfy](https://github.com/beloncfy)**.

## Languages
The app speaks **English** and **简体中文 (Simplified Chinese)**. Use the drop-down at the top right of the window to switch at any time; your folder, settings and results stay as they are. The choice is remembered (in `%LOCALAPPDATA%\PhotoDeduplicator\settings.json`). On first start the app uses Chinese if your Windows language is Chinese, otherwise English.

To add another language, copy the `"en"` block in `i18n.py`, translate the texts, and add the language to `LANGUAGES`.

The **About** button at the bottom of the sidebar shows the version, the author and a link to this project.

The **Changelog** button in About opens the version history, one version per page.
To add a version, put a new entry at the top of `CHANGELOG` in `changelog.py` (the About window and this list read it), then tag the release.

## How to use
1. **Choose a folder.** Turn on *Include subfolders* if you want subfolders scanned too.
2. **How similar?** Pick a level, then click **Scan photos**.
   * **Strict** (default): only exact or near-identical copies.
   * **Normal**: also resized and re-saved copies, and small exposure differences.
   * **Loose**: also burst shots with small changes in pose or framing.
3. **Review** the gallery:
   * **BEST SHOT** (green): the photo that is kept, with the reasons it won.
   * **REMOVE** (red): duplicates that will be removed.
   * **KEEP** (amber): duplicates you unticked; they are kept as well.

   On any duplicate you can untick **Remove**, or click **Set as best** to keep that one instead.
   Everything is one continuous scroll: groups of similar photos first, then your unique photos (grey, never touched). Behind the scenes the list is split into **pages of about 60 photos**, and only two neighbouring pages are ever loaded, so memory stays flat even with tens of thousands of photos:
   * Scroll to the end of page 1 and page 2 loads below it, seamlessly. Keep going and page 3 loads while page 1, now far above, is released.
   * Scroll or drag the scrollbar back up and the previous page loads above, so you can always go back. Whatever you are looking at never jumps.
   * The **page bar** under the list shows the page you are on ("Photos 121–180 of 842") and lets you jump to any page (‹ 1 … 4 **5** 6 … 14 ›).
   * **Scrolling:** mouse wheel, scrollbar, **PageUp / PageDown** (they flow across pages automatically), **Home / End** (first / last page) and the up / down arrow keys.
   * **Click a photo** to open it large. In a group of similar photos, use the **‹ ›** buttons (or the **← →** keys) to step through every photo of that group, and decide right there: tick or untick **Remove this photo**, or click **Set as best shot**. The gallery behind updates immediately. **Esc** closes the preview.
4. **Clean up.** Choose what happens to the duplicates, then click **Remove duplicates**:
   * **Moved to `_Duplicates` folder** (default and safest; nothing is deleted)
   * Sent to Recycle Bin
   * Deleted permanently

A `dedup_report.csv` file recording what was removed is saved in the photo folder.

### Fast re-scans
The analysis of each photo is stored in a small local database (`%LOCALAPPDATA%\PhotoDeduplicator\cache.db`), which the app manages automatically:
* **A new scan** (first scan after opening the app, another folder, or a change to *Include subfolders*) starts with a fresh database.
* **Changing the similarity level** regroups the same folder within about a second, using the saved analysis. Changing it also resets any manual choices you made.

## How the best shot is chosen
Photos in a group are compared with each other in a strict order of priority:

1. **Sharpness and clarity come first.** Only the sharpest photos stay in the running: overall sharpness plus the sharpness of the subject, so a blurred background is not penalised. A noticeably blurrier photo never wins, whatever else it has. Differences too small to see count as a tie.
2. **People: complete faces, looking at the camera, eyes open, then smiling.** When the photos contain people, the winner among the sharpest photos is the one with the most complete faces: not covered by a mask, a hand or an object, and not cut off at the edge. Those faces should look at the camera with their eyes open, and a smile counts on top.
3. **Everything else decides the rest**, as before: good exposure, contrast, low noise, composition, resolution and detail, faces sharp, and the original file rather than a "Copy".

The score shown on each photo follows the same order, so the photo with the highest score is always the best shot.

A photo is only removed if it is directly similar to the photo being kept. Unreadable files are skipped and left untouched.

## Building `PhotoDeduplicator.exe`
**Option A: on a Windows PC.** Install Python 3.9 or newer from python.org and double-click **`build_exe.bat`**. The script finds Python automatically. The result is `dist\PhotoDeduplicator.exe`, a single file that needs no installation.

**Option B: GitHub Actions (no Windows PC needed).** Open *Actions → Build Windows EXE → Run workflow*, then download `PhotoDeduplicator.exe` from the run's artifacts. Pushing a tag such as `v1.0.0` also triggers a build.

## Publishing a new version
1. Add the new version at the top of `CHANGELOG` in `changelog.py` (version, date, English and Chinese lines). The app's About window and Changelog read it.
2. Run `./git_push.sh "Version 1.0.1"` (on Windows: from Git Bash). It pushes the code, sees that the version is not released yet and asks **Publish release v1.0.1 now?**. Answer yes, and GitHub builds `PhotoDeduplicator.exe` and publishes a Release with the notes from `changelog.py`. The script waits and prints the download link, usually about 2 minutes later.
   * `./git_push.sh --status`: is the current version released?
   * `./git_push.sh --yes`: publish without asking. `--no-release`: push code only.

## Command line (optional)
```
python dedup_core.py "D:\Photos" --recursive --level strict --action report   # preview only
python dedup_core.py "D:\Photos" --action move                                  # move duplicates
```

## Credits
Photo Deduplicator was created by **[beloncfy](https://github.com/beloncfy)**.
It is built with OpenCV, Pillow, pillow-heif, CustomTkinter and Send2Trash.
