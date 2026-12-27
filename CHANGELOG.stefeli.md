# Changelog of the stefeli build

What this build has on top of upstream ContiTool. Upstream's own changes are in `CHANGELOG.md`.
When upstream takes over one of these, move its entry to "Accepted upstream" at the bottom.

## 2.3.0-rc60+stefeli.1 — 2026-12-27

Based on upstream `v2.3.0-rc60`.

- 🇬🇧 **6C rear view camera (5Q0980556, SW 0231):** read the calibration status, save a backup, write angles or a saved block, clear B2010. On the start page, in the bus scan and as `contitool rvc`. Tested on a simulated camera only.
- 🇬🇧 **Start page:** the 09 BCM marker points at the driver's footwell instead of the floor under the seat.

## 2.3.0-rc59+stefeli.1 — 2026-12-25

Based on upstream `v2.3.0-rc59`.

- 🇬🇧 **This build looks for updates in `magna413/mqb_contitool`, not upstream,** and has its own version suffix `+stefeli.N`.
- 🇬🇧 **19 J533 — KSCHUTZ key-load site found in SW `6383`** (PR #437).
- 🇬🇧 **19 J533 — bootloader key loop count taken from the ECU's CodeFlash, also when flashing an FRF** (PR #438, #439).
- 🇬🇧 **19 J533 — dataset block `0x3080` named: range prediction for electric cars** (PR #440).
- 🇷🇺 **19 J533 — редактор прогноза запаса хода для электромобилей (ZDC #3, датасет `5J00`):** порог предупреждения о малом запасе хода, масса, сглаживание, ограничения мощности и источник данных маршрута.
- 🇷🇺 **19 J533 — импорт файлов ODIS:** принимается запись байтов `0x35,0x4A,…`, импортируются все блоки файла, а не только первый.
- 🇬🇧 **19 J533 — range prediction editor for electric cars (ZDC #3, dataset `5J00`):** low-range warning limits, vehicle mass, smoothing, power limits and route data source.
- 🇬🇧 **19 J533 — ODIS file import:** accepts bytes written as `0x35,0x4A,…` and imports every block in the file, not just the first.
- 🇷🇺 **Диагностический фильтр шлюза читается из самого шлюза (`19`, `22 539B`).** При сканировании шины ContiTool предупреждает, только если фильтр включён (шлюз отбрасывает `27`/`2E`/`31`), а не при каждом закрытом капоте. Контакт капота (`09 BCM`, `DID 0x1961`) остаётся запасным вариантом для шлюзов без `539B`.
- 🇬🇧 **The gateway diagnostic filter is read from the gateway itself (`19`, `22 539B`).** During a bus scan ContiTool warns only when the filter is on (the gateway drops `27`/`2E`/`31`), not whenever the bonnet is closed. The bonnet contact (`09 BCM`, `DID 0x1961`) stays as the fallback for gateways without `539B`.
- 🇷🇺 **17 Kombi — перед чтением проверяется диагностический фильтр шлюза (`22 539B`), а не только капот.** Подсказка при молчании на `27 03` теперь называет этот фильтр.
- 🇬🇧 **17 Kombi — before a read the gateway diagnostic filter (`22 539B`) is checked, not just the bonnet.** The hint for an unanswered `27 03` now names this filter.
- 🇷🇺 **19 J533 — страница «Диагностический фильтр».** Кнопка читает состояние (`22 539B`) и историю выключений фильтра (`22 539C`): дата, пробег, причина. Только чтение.
- 🇬🇧 **19 J533 — "Diagnostic filter" page.** A button reads the status (`22 539B`) and the history of when the filter was switched off (`22 539C`): date, mileage, reason. Read-only.
- 🇷🇺 **19 J533 — запись внешней EEPROM (`ST M95640`): `can write-eeprom -i Eeprom.bin --yes`.** Пишутся только отличающиеся 32-байтные страницы, затем вся EEPROM читается и сравнивается. До записи текущая EEPROM сохраняется, а файл принимается только от этого же шлюза (`FAZIT`/`VCRN` из `Cflash.bin`/`Dflash.bin` в той же папке), с тем же номером и версией ПО и с верными `CRC-16`. Проверено на эмуляторе и на реальном `3Q0907530AD` SW `6383`.
- 🇬🇧 **19 J533 — writing the external EEPROM (`ST M95640`): `can write-eeprom -i Eeprom.bin --yes`.** Only the 32-byte pages that differ are written, then the whole EEPROM is read back and compared. The current EEPROM is saved first, and the file must come from this very gateway (`FAZIT`/`VCRN` from `Cflash.bin`/`Dflash.bin` in the same folder), with the same part number and software version and valid `CRC-16`. Tested on the emulator and on a real `3Q0907530AD` SW `6383`.
- 🇷🇺 **19 J533 — кнопка «Записать файл EEPROM…» на странице «EEPROM и OPBT».** Делает то же, что `can write-eeprom`, после подтверждения.
- 🇬🇧 **19 J533 — “Write EEPROM file…” button on the EEPROM & OPBT page.** Does the same as `can write-eeprom`, after a confirmation.
- 🇷🇺 **19 J533 — выключение диагностического фильтра:** кнопка на странице фильтра сохраняет EEPROM, переводит фильтр в состояние «не активировался» и очищает его историю.
- 🇬🇧 **19 J533 — turn off the diagnostic filter:** a button on the filter page saves the EEPROM, sets the filter to never activated and empties its history.
- 🇷🇺 **19 J533 — запись внешней EEPROM (`ST M95640`): `can write-eeprom -i Eeprom.bin --yes`.** Пишутся только отличающиеся 32-байтные страницы, затем вся EEPROM читается и сравнивается. До записи текущая EEPROM сохраняется, а файл принимается только от этого же шлюза (`FAZIT`/`VCRN` из `Cflash.bin`/`Dflash.bin` в той же папке), с тем же номером и версией ПО и с верными `CRC-16`. Проверено на эмуляторе и на реальном `3Q0907530AD` SW `6383`.
- 🇬🇧 **19 J533 — writing the external EEPROM (`ST M95640`): `can write-eeprom -i Eeprom.bin --yes`.** Only the 32-byte pages that differ are written, then the whole EEPROM is read back and compared. The current EEPROM is saved first, and the file must come from this very gateway (`FAZIT`/`VCRN` from `Cflash.bin`/`Dflash.bin` in the same folder), with the same part number and software version and valid `CRC-16`. Tested on the emulator and on a real `3Q0907530AD` SW `6383`.
- 🇷🇺 **19 J533 — кнопка «Записать файл EEPROM…» на странице «EEPROM и OPBT».** Делает то же, что `can write-eeprom`, после подтверждения.
- 🇬🇧 **19 J533 — “Write EEPROM file…” button on the EEPROM & OPBT page.** Does the same as `can write-eeprom`, after a confirmation.

## Accepted upstream

