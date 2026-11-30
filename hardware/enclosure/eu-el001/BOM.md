# EU BOM — BB-PI4-EU-001

Reference parts list for the **European EU S15 enclosure** (two replacement speakers, front-loading microphone).
Print files: [base-print.stl](exports/base-print.stl) · [lid-print.stl](exports/lid-print.stl) · [microphone-floor-print.stl](exports/microphone-floor-print.stl).

Prices checked 27 Sep 2026; retailers change stock and pricing. We don't endorse any retailer.

| # | Part | Qty | Buy | Notes |
| --- | --- | --- | --- | --- |
| 1 | Raspberry Pi 4 Model B (1 GB) | 1 | [Welectron €39.90](https://www.welectron.com/Raspberry-Pi-4-B-1-GB) | Reference board at reviewed coordinates |
| 2 | 32 GB microSD card | 1 | [Conrad €14.99](https://www.conrad.de/de/p/sandisk-ultra-microsdhc-microsdhc-karte-32-gb-class-10-uhs-i-inkl-sd-adapter-2336835.html) | SanDisk Ultra A1, with adapter |
| 3 | Replacement USB microphone | 1 | — | Measured envelope 62.5 × 62.5 × 20 mm (width × depth × height). Connector position, cable bend and acoustic inlet unmeasured; verify fit in the S15 slide-in cradle and removable floor |
| 4 | USB replacement speakers | 2 | — | Each measured at 86 × 80 × 102 mm (width × depth × height); USB leads required. Rear cross-sections, corner radii, grille details and connector positions remain modelling assumptions; see `parameters.json` |
| 5 | EU USB mains supply | 1 | [Welectron €7.50](https://www.welectron.com/Offizielles-Raspberry-Pi-4-Steckernetzteil-USB-C-51V-3A) | Official 15 W USB-C, EU plug (also [BerryBase €7.90](https://www.berrybase.de/offizielles-raspberry-pi-usb-c-netzteil-5-1v-3-0a-eu-schwarz)) |
| 6 | EG STARTS 100 mm illuminated arcade button, blue | 1 | [amazon.de €11.00](https://www.amazon.de/dp/B072JLSH34) | |
| 7 | Enclosure lid (EU S15, 3D-printed) | 1 | Print it | [lid-print.stl](exports/lid-print.stl) — 247.5 × 160 × 100.9 mm; check printer capacity |
| 8 | Enclosure base (EU S15, 3D-printed) | 1 | Print it | [base-print.stl](exports/base-print.stl) — 247 × 160 mm; check print-bed capacity |
| 9 | Mounting fasteners | — | [Conrad €16.95](https://www.conrad.de/de/p/thicon-models-20139-schraubensortiment-300-st-2898917.html) | M3 screw/nut/washer assortment, 300 pc |
| 10 | Internal wiring / connectors | — | — | Match terminal sizes on your button before ordering |
| 11 | Double-sided mounting tape | — | — | For speaker-pair retention; verify thickness against the S14 guide clearances |
| 12 | PLA feedstock | — | [3DJake $18.05/kg](https://www.3djake.com/esun/pla-black-7?sai=11751) | eSUN PLA+, 1.75 mm |
| 13 | Microphone floor plate (3D-printed) | 1 | [microphone-floor-print.stl](exports/microphone-floor-print.stl) | 63.7 × 63.7 × 0.4 mm; rests on the existing cradle ledges and leaves 0.1 mm nominal roof clearance |

Slice the three `*-print` STLs in millimeters; the base floor, lid roof and microphone-floor underside lie on Z=0.
See [eu-el001/README.md](README.md) for CAD source, rebuild instructions and review notes.

The Waveshare PN532 HAT and NFC cards used by older builds are retired and are
not part of the current BOM. Do not purchase them for this enclosure.
