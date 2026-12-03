@echo off
echo Flashing SMS sender. The TCP firmware on the board will be replaced.
C:\avrdude\avrdude.exe -c usbasp -p m8515 -U flash:w:firmware.hex:i
if errorlevel 1 (
  echo FLASH FAILED
  exit /b 1
)
echo FLASH OK
exit /b 0
