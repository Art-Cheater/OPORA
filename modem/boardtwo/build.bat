@echo off
setlocal
set PATH=C:\avr-gcc\bin;%PATH%

echo SMS sender for ATmega8515 @ 6 MHz
avr-gcc -mmcu=atmega8515 -DF_CPU=6000000UL -Os -flto -mcall-prologues -std=gnu99 -Wall -Wextra -ffunction-sections -fdata-sections -Wl,--gc-sections,--relax -o firmware.elf main.c
if errorlevel 1 exit /b 1

avr-objcopy -O ihex -R .eeprom firmware.elf firmware.hex
if errorlevel 1 exit /b 1

avr-size --format=berkeley firmware.elf
echo BUILD OK
exit /b 0
