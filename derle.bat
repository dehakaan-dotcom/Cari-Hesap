@echo off
rem CariDefter.exe dosyasini Windows'ta yeniden uretir. Python 3.12 ya da ustu gerekir.
cd /d "%~dp0"
py -m pip install -r requirements.txt pyinstaller==6.22.3 || exit /b 1
py -m PyInstaller --noconfirm --onefile --noconsole --name CariDefter --icon simge.ico --version-file surum.txt --add-data "arayuz.html;." --collect-all pypdfium2 --collect-all pypdfium2_raw cari_defter.py || exit /b 1
echo Hazir: dist\CariDefter.exe
