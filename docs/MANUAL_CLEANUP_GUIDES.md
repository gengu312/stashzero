# Manual Batch Cleanup Guides & Organize-Only Workflows

StashZero follows a **safety-first** cleanup philosophy:
- **Never automate aggressive deletion on strict anti-bot platforms** (`xiaohongshu`, `douyin`).
- **Never touch items you want to keep as active memos** (`keep_in_source: true`, whitelisted folders, or `organize_only` platforms).
- **Never clean anything that failed `stashzero verify`**.

When you run `stashzero clean --run-id <run_id>`, any `MANUAL_GUIDE` connector with verified, non-kept, non-whitelisted items automatically emits a ready-to-use checklist at:

```text
~/.local/share/stashzero/runs/<run_id>/06_manual_cleanup/<connector>_manual_cleanup.md
```

---

## Choosing "Organize-Only" vs "Selective Cleanup"

Before clearing any platform, choose the mode that fits how you actually use that app:

1. **Organize-Only (只归纳不清理)** — Best when you use Xiaohongshu or local note exports as an active mobile memo:
   ```yaml
   # In ~/.config/stashzero/config.yaml
   cleanup:
     platform_policies:
       xiaohongshu: "organize_only"
       local-folder: "organize_only"
   ```
   Or per run:
   ```bash
   stashzero clean --run-id <run_id> --organize-only
   # Or exclude specific platforms from cleanup:
   stashzero clean --run-id <run_id> --exclude-sources xiaohongshu,douyin
   ```
2. **Keep Specific Folders Forever**:
   ```bash
   stashzero clean --run-id <run_id> --keep-folders "Music,Keep Forever,备忘录,探店,菜谱"
   ```
3. **Keep Individual Memo Items**:
   Set `keep_in_source: yes` (or `true`) in your review sheet (`03_review.md` / `.csv` / `.json`). Those items are still extracted, archived into your knowledge base, and verified — and automatically omitted from both API cleanup and manual deletion checklists!

---

## Platform-by-Platform Fast Manual Batch Deletion

### Xiaohongshu (小红书) — `CleanupMode.MANUAL_GUIDE`
1. Open the **Xiaohongshu mobile app** → **我 (Me)** → **收藏 (Favorites)** → **专辑 (Boards/Collections)**.
2. Open the generated `xiaohongshu_manual_cleanup.md`, which groups verified notes by board/folder (and already excludes `keep_in_source` & whitelisted folders).
3. Inside each board, tap **管理 (Manage)** at the top-right to enable multi-select.
4. Select the verified notes in batches of 10–30 and tap **取消收藏 (Remove)**.

### Douyin (抖音) — `CleanupMode.MANUAL_GUIDE`
1. Open the **Douyin mobile app** → **我 (Me)** → **收藏 (Favorites)** → **视频 / 收藏夹**.
2. Open `douyin_manual_cleanup.md` grouped by collection name.
3. Tap **管理 (Manage)** inside each collection to batch-select verified videos and tap **取消收藏**.

### X / Twitter — `CleanupMode.MANUAL_GUIDE` (default)
- **Fastest Inbox Zero reset** (when ALL exported X bookmarks are verified and none have `keep_in_source: true`):
  1. Open X Web → **Bookmarks**.
  2. Click the **... (More)** menu at top-right → **Clear all Bookmarks**.
- **Selective cleanup** (when keeping some bookmarks on X):
  Use `x_manual_cleanup.md` to open and unbookmark individual posts cleanly.

### Zhihu (知乎收藏夹) — `CleanupMode.MANUAL_GUIDE`
1. Open Zhihu Web → **个人主页 → 收藏夹 (Collections)**.
2. Follow `zhihu_manual_cleanup.md` folder by folder to remove verified answers/articles, or delete an entire collection once all its items are archived and verified.

### YouTube — `CleanupMode.MANUAL_GUIDE`
1. Open YouTube → **Watch Later** (or the target playlist).
2. Follow `youtube_manual_cleanup.md` to remove verified videos via the three-dot menu → **Remove from Watch Later** (or **Remove watched videos** for items you already watched).
