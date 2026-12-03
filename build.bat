@echo off
chcp 65001 >nul
cd /d "%~dp0"
python -m pip install --quiet pillow tkinterdnd2 pyinstaller
python make_icon.py
python -m PyInstaller --noconfirm --clean --onefile --windowed ^
  --name HwpxMasker ^
  --icon icon.ico ^
  --add-data "icon.ico;." ^
  --collect-all tkinterdnd2 ^
  --exclude-module numpy ^
  hwpx_masker.py
echo.
echo 완료: dist\HwpxMasker.exe
pause
