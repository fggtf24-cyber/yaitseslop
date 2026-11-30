; Яйцеслоп — установщик (NSIS 3, Unicode). Копирует программу и запускает install.ps1,
; который скачивает Python 3.12, библиотеки и ffmpeg. Ставится в профиль пользователя, без прав админа.
; Сборка: installer\build.ps1
Unicode true
SetCompressor /SOLID lzma
ManifestDPIAware true
RequestExecutionLevel user

!define APPNAME "Яйцеслоп"
!define REGKEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\Yaitseslop"
!ifndef VERSION
  !define VERSION "1.0.0"
!endif

Name "${APPNAME}"
OutFile "..\dist\Yaitseslop-Setup.exe"
InstallDir "$LOCALAPPDATA\Programs\Yaitseslop"
InstallDirRegKey HKCU "Software\Yaitseslop" "InstallDir"
BrandingText "${APPNAME} ${VERSION}"
VIProductVersion "${VERSION}.0"
VIAddVersionKey /LANG=1049 "ProductName" "${APPNAME}"
VIAddVersionKey /LANG=1049 "FileDescription" "Установщик ${APPNAME}"
VIAddVersionKey /LANG=1049 "FileVersion" "${VERSION}"
VIAddVersionKey /LANG=1049 "ProductVersion" "${VERSION}"

!include "MUI2.nsh"
!define MUI_ICON "..\icon.ico"
!define MUI_UNICON "..\icon.ico"
!define MUI_ABORTWARNING
!define MUI_FINISHPAGE_RUN
!define MUI_FINISHPAGE_RUN_FUNCTION RunApp
!define MUI_FINISHPAGE_RUN_TEXT "Запустить ${APPNAME}"

!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "Russian"

Section "Install"
  SetDetailsView show
  SetOutPath "$INSTDIR"
  File "..\app.py"
  File "..\core.py"
  File "..\stocks.py"
  File "..\update.py"
  File "..\version.txt"
  File "..\requirements.txt"
  File "..\README.md"
  File "..\icon.ico"
  SetOutPath "$INSTDIR\ui"
  File "..\ui\index.html"
  File "..\ui\logo.png"
  SetOutPath "$INSTDIR\installer"
  File "install.ps1"
  CreateDirectory "$INSTDIR\presets"
  SetOutPath "$INSTDIR"
  WriteUninstaller "$INSTDIR\Uninstall.exe"

  DetailPrint "Скачиваю Python, библиотеки и ffmpeg — 2–5 минут, нужен интернет…"
  nsExec::ExecToLog 'powershell -NoProfile -ExecutionPolicy Bypass -File "$INSTDIR\installer\install.ps1"'
  Pop $0
  StrCmp $0 "0" +3
    MessageBox MB_ICONEXCLAMATION "Установка не завершилась (код $0). Текст ошибки — в списке выше. Проверь интернет и запусти установщик ещё раз."
    Abort

  CreateShortCut "$DESKTOP\${APPNAME}.lnk" "$INSTDIR\.venv\Scripts\pythonw.exe" '"$INSTDIR\app.py"' "$INSTDIR\icon.ico" 0
  CreateShortCut "$SMPROGRAMS\${APPNAME}.lnk" "$INSTDIR\.venv\Scripts\pythonw.exe" '"$INSTDIR\app.py"' "$INSTDIR\icon.ico" 0

  WriteRegStr HKCU "Software\Yaitseslop" "InstallDir" "$INSTDIR"
  WriteRegStr HKCU "${REGKEY}" "DisplayName" "${APPNAME}"
  WriteRegStr HKCU "${REGKEY}" "DisplayVersion" "${VERSION}"
  WriteRegStr HKCU "${REGKEY}" "DisplayIcon" "$INSTDIR\icon.ico"
  WriteRegStr HKCU "${REGKEY}" "InstallLocation" "$INSTDIR"
  WriteRegStr HKCU "${REGKEY}" "URLInfoAbout" "https://github.com/fggtf24-cyber/yaitseslop"
  WriteRegStr HKCU "${REGKEY}" "UninstallString" '"$INSTDIR\Uninstall.exe"'
  WriteRegStr HKCU "${REGKEY}" "QuietUninstallString" '"$INSTDIR\Uninstall.exe" /S'
  WriteRegDWORD HKCU "${REGKEY}" "NoModify" 1
  WriteRegDWORD HKCU "${REGKEY}" "NoRepair" 1
  WriteRegDWORD HKCU "${REGKEY}" "EstimatedSize" 400000
SectionEnd

Function RunApp
  SetOutPath "$INSTDIR"
  Exec '"$INSTDIR\.venv\Scripts\pythonw.exe" "$INSTDIR\app.py"'
FunctionEnd

Section "Uninstall"
  Delete "$DESKTOP\${APPNAME}.lnk"
  Delete "$SMPROGRAMS\${APPNAME}.lnk"
  RMDir /r "$INSTDIR\.venv"
  RMDir /r "$INSTDIR\tools"
  RMDir /r "$INSTDIR\ui"
  RMDir /r "$INSTDIR\installer"
  RMDir /r "$INSTDIR\__pycache__"
  ; файлы программы; settings.json и presets\ — пользовательские, тоже убираем (иначе папка останется)
  RMDir /r "$INSTDIR\presets"
  Delete "$INSTDIR\*.*"
  RMDir "$INSTDIR"
  DeleteRegKey HKCU "${REGKEY}"
  DeleteRegKey HKCU "Software\Yaitseslop"
SectionEnd
