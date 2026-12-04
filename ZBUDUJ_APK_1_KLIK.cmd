@echo off
setlocal
title FIFA NIGHT R42 - APK V16
cd /d "%~dp0mobile" || goto :err
set "EAS_NO_VCS=1"
set "EAS_PROJECT_ROOT=%CD%"
echo ======================================================
echo FIFA NIGHT FLEX 1.1.3 / R42 / Android V16
echo APK build - Expo EAS (cloud)
echo ======================================================
where node >nul 2>nul || goto :node_missing
where npm >nul 2>nul || goto :node_missing
where npx >nul 2>nul || goto :node_missing
node --version
call npm.cmd --version || goto :err
echo [1/5] Instalacja zaleznosci...
call npm.cmd install || goto :err
echo [2/5] Weryfikacja lokalnych herbow...
call npm.cmd run verify:teams || goto :err
echo [3/5] Sprawdzenie TypeScript...
call npm.cmd run check || goto :err
echo [4/5] Expo Doctor...
call npx.cmd --yes expo-doctor || goto :err
echo [5/5] Expo EAS...
call npx.cmd --yes eas-cli@latest whoami || goto :login
goto :build
:login
echo Zaloguj sie do dotychczasowego konta Expo (kubsi).
call npx.cmd --yes eas-cli@latest login || goto :err
call npx.cmd --yes eas-cli@latest whoami || goto :err
:build
echo.
echo Uzyj dotychczasowego klucza podpisujacego. Nie generuj nowego.
echo Start budowania APK w EAS...
call npx.cmd --yes eas-cli@latest build --platform android --profile preview || goto :err
echo.
echo GOTOWE. Link do buildu / APK znajduje sie powyzej.
pause
exit /b 0
:node_missing
echo Brak Node.js / npm / npx. Zainstaluj Node.js LTS i uruchom ponownie.
pause
exit /b 1
:err
echo.
echo BUILD ZATRZYMANY. Skopiuj komunikat bledu powyzej.
pause
exit /b 1
