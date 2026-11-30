@echo off
setlocal
cd /d "%~dp0mobile"
echo === FIFA NIGHT 1.1.3 - V16 APK BUILD ===
where npm >nul 2>nul || (echo ERROR: npm nie jest zainstalowany lub nie ma go w PATH. & pause & exit /b 1)
where npx >nul 2>nul || (echo ERROR: npx nie jest zainstalowany lub nie ma go w PATH. & pause & exit /b 1)
echo [1/5] Instalacja/aktualizacja zaleznosci...
call npm.cmd install || goto :err
echo [2/5] Weryfikacja lokalnych herbow...
call npm.cmd run verify:teams || goto :err
echo [3/5] TypeScript check...
call npm.cmd run check || goto :err
echo [4/5] Expo Doctor...
call npx.cmd expo-doctor || goto :err
echo [5/5] Sprawdzenie EAS...
call npx.cmd eas-cli@latest whoami || goto :login
goto :build
:login
echo.
echo Nie jestes zalogowany do EAS. Uruchamiam logowanie...
call npx.cmd eas-cli@latest login || goto :err
call npx.cmd eas-cli@latest whoami || goto :err
:build
echo.
echo Start builda APK preview...
call npx.cmd eas-cli@latest build --platform android --profile preview || goto :err
echo.
echo GOTOWE. EAS poda link do APK.
pause
exit /b 0
:err
echo.
echo BUILD ZATRZYMANY. Sprawdz komunikat powyzej.
pause
exit /b 1
