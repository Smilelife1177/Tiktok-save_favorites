# 📱 TikTok Favorites Downloader

A user-friendly Python tool for downloading your saved TikTok **videos** and **photo carousels** ("Favorites") via browser automation and `yt-dlp`.

---

## ✨ Features

- **🎬 Videos & 📸 Photo Carousels:** Downloads both regular TikTok videos and multi-image `/photo/` posts in full quality.
- **🚀 Smart Browser Session:** Uses Playwright with a local profile (`browser_profile/`) so you log in once.
- **⏭️ Smart Skipping:** Skips videos and photos that are already downloaded (unless `--overwrite` is used).
- **📂 Creator Organization:** Automatically organizes media into `downloads/<creator>/`.
- **🎛️ Flexible CLI:** Filter by `--type videos` / `--type photos`, customize `--output`, or run interactively without arguments.

---

## 🛠️ Installation and Setup

### 1. Automated Setup (Windows)
```powershell
.\setup_venv.ps1
```

### 2. Activate Virtual Environment
```powershell
.\venv\Scripts\activate
```

*(If TikTok changes its web layout and `yt-dlp` stops extracting videos, update it via `pip install --upgrade yt-dlp curl-cffi`.)*

---

## 🚀 Usage

Basic usage:
```powershell
python main.py your_name --count 20
```

Or run interactively (it will ask for your nickname):
```powershell
python main.py
```

### Useful Options
- `--count N` / `-c N`: Maximum number of favorites to collect (default: `100`)
- `--type {all,videos,photos}` / `-t`: Download all favorites, only videos, or only photo carousels
- `--output DIR` / `-o DIR`: Custom output directory (default: `downloads`)
- `--workers N` / `-w N`: Number of parallel download workers (default: `3`)
- `--photo-audio`: Also save background `.mp3` audio for photo posts
- `--overwrite`: Re-download files even if they already exist
- `--verbose` / `-v`: Show full `yt-dlp` diagnostic logs

Examples:
```powershell
# Download up to 20 saved videos and photos
python main.py name --count 20

# Download only photo carousels into a custom folder
python main.py @name --count 30 --type photos --output saved_photos
```

---

## 🧪 Running Tests

```powershell
python -m unittest discover -s tests -v
```

---

## ⚠️ Disclaimer

This project is created solely for personal use and educational purposes. Use responsibly in accordance with TikTok's terms of service.

## 📄 License

MIT License — see [LICENSE](LICENSE).
