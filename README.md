# Bản tin Tech & AI

Trang tin cá nhân gom tin nổi bật 7 ngày gần nhất, chia 4 tab: Technical mới, Model AI mới, Công cụ AI cho dev, Plugin/skills & MCP.

- `scripts/build_feed.py`: gom tin từ Hacker News, Lobsters, GitHub, Hugging Face, DEV và RSS của các blog chính thức (chỉ dùng thư viện chuẩn Python), ghi ra `site/feed.json`. Tóm tắt được dịch sang tiếng Việt (Google Translate, có cache giữa các lần chạy).
- `site/index.html`: trang web tĩnh đọc `feed.json`.
- `.github/workflows/update.yml`: chạy mỗi ngày 6:00 sáng giờ Việt Nam và đăng lên GitHub Pages. Muốn cập nhật ngay: tab **Actions** → "Cập nhật bản tin" → **Run workflow**.

Thêm/bớt nguồn: sửa danh sách `FEEDS` và từ khoá `KW` trong `scripts/build_feed.py`.
