"""kicad-cli JSON reports captured from real runs, cut down to one violation per type.

Captured with kicad-cli 10.0.8 running in German, so every description is localised text: the
parsers must not need it. ERC and DRC come from the two-layer THT board of board-project
(``--severity-all``, DRC with ``--schematic-parity``); the courtyard DRC from a small board like
the one ``board_fixtures`` builds, R1 and R2 overlapping, footprint UUIDs ...0001 and ...0002.
The reports are kept as Python data so the lines stay short; ``*_JSON`` is the JSON text.
"""

from __future__ import annotations

import json
from typing import Any

ERC_REPORT: dict[str, Any] = {
    "$schema": "https://schemas.kicad.org/erc.v1.json",
    "coordinate_units": "mm",
    "date": "2026-12-03T17:44:56",
    "ignored_checks": [
        {"description": "Global label only appears once in the schematic", "key": "single_global_label"},
        {"description": "Four connection points are joined together", "key": "four_way_junction"},
    ],
    "included_severities": ["error", "warning", "exclusion"],
    "kicad_version": "10.0.8",
    "sheets": [
        {
            "path": "/",
            "uuid_path": "/181ecfc0-af1f-5a70-b11a-d24df3cda404",
            "violations": [
                {
                    "description": 'Symbol "MountingHole" stimmt nicht mit Kopie in '
                    'Bibliothek "Mechanical" \u00fcberein',
                    "items": [
                        {
                            "description": "Symbol H1 [MountingHole]",
                            "pos": {"x": 22.86, "y": 121.92},
                            "uuid": "4346372e-b487-58d7-bb7a-35d182fa1b2e",
                        }
                    ],
                    "severity": "warning",
                    "type": "lib_symbol_mismatch",
                },
                {
                    "description": 'Die aktuelle Konfiguration enth\u00e4lt die Footprint-Bibliothek "my_parts" nicht',
                    "items": [
                        {
                            "description": "Symbol U1 [L7805]",
                            "pos": {"x": 123.19, "y": 31.75},
                            "uuid": "bc3ebd6d-445c-5ea6-9b09-bc25bd75db7b",
                        }
                    ],
                    "severity": "warning",
                    "type": "footprint_link_issues",
                },
            ],
        },
        {
            "path": "/adc_frontend1/",
            "uuid_path": "/181ecfc0-af1f-5a70-b11a-d24df3cda404/91f407f2-f358-5ff4-aba6-2bfebe26ec3d",
            "violations": [
                {
                    "description": "Input Power pin not driven by any Output Power pins",
                    "items": [
                        {
                            "description": "Symbol #PWR001 Pin 1 [Stromversorgung, Linie]",
                            "pos": {"x": 25.4, "y": 49.53},
                            "uuid": "114ce5b5-ac40-5ff7-a46a-9a46f55d7304",
                        }
                    ],
                    "severity": "error",
                    "type": "power_pin_not_driven",
                }
            ],
        },
        {
            "path": "/analog_inputs1/",
            "uuid_path": "/181ecfc0-af1f-5a70-b11a-d24df3cda404/5d4ed2cc-3e5c-50e7-afac-9a5712c108c1",
            "violations": [],
        },
        {
            "path": "/mcu1/",
            "uuid_path": "/181ecfc0-af1f-5a70-b11a-d24df3cda404/4b00001b-bc96-5568-b3df-f261587b4ba1",
            "violations": [],
        },
        {
            "path": "/output_buffer1/",
            "uuid_path": "/181ecfc0-af1f-5a70-b11a-d24df3cda404/99a98999-8a0b-50e0-9d4b-d836e4fea24c",
            "violations": [
                {
                    "description": "Pin not connected",
                    "items": [
                        {
                            "description": "Symbol U3 Pin 6 [Tri-State, Linie]",
                            "pos": {"x": 60.96, "y": 64.77},
                            "uuid": "102b5e59-72f7-511f-b2a9-7f24e100ab9f",
                        }
                    ],
                    "severity": "error",
                    "type": "pin_not_connected",
                }
            ],
        },
        {
            "path": "/power_input1/",
            "uuid_path": "/181ecfc0-af1f-5a70-b11a-d24df3cda404/e93bfae6-ee5b-55c2-b663-46ad387317a1",
            "violations": [
                {
                    "description": "Input Power pin not driven by any Output Power pins",
                    "items": [
                        {
                            "description": "Symbol U1 Pin 1 [IN, Stromversorgung, Linie]",
                            "pos": {"x": 115.57, "y": 31.75},
                            "uuid": "e60acc52-4c9f-5c5a-a219-17324a59007b",
                        }
                    ],
                    "severity": "error",
                    "type": "power_pin_not_driven",
                }
            ],
        },
    ],
    "source": "pwm_attiny_tht.kicad_sch",
}

DRC_REPORT: dict[str, Any] = {
    "$schema": "https://schemas.kicad.org/drc.v1.json",
    "coordinate_units": "mm",
    "date": "2026-12-03T17:44:59",
    "ignored_checks": [
        {"description": "Footprint has no courtyard defined", "key": "missing_courtyard"},
        {"description": "Track endpoint not centered on via", "key": "track_not_centered_on_via"},
    ],
    "included_severities": ["error", "warning", "exclusion"],
    "kicad_version": "10.0.8",
    "schematic_parity": [
        {
            "description": "MountingHole_3.2mm_M3 stimmt nicht mit dem Footprint des "
            "Symbols (MountingHole:MountingHole_3.2mm_M3) \u00fcberein.",
            "items": [
                {
                    "description": "Footprint H1",
                    "pos": {"x": 3.598736, "y": 3.6},
                    "uuid": "744b248e-7b23-4b32-acfa-0a60aca4c8d6",
                }
            ],
            "severity": "warning",
            "type": "footprint_symbol_mismatch",
        },
        {
            "description": 'Feld "Description" weicht ab (PCB: "", Schaltplan: "Mounting Hole without connection")',
            "items": [
                {
                    "description": "Footprint H1",
                    "pos": {"x": 3.598736, "y": 3.6},
                    "uuid": "744b248e-7b23-4b32-acfa-0a60aca4c8d6",
                }
            ],
            "severity": "warning",
            "type": "footprint_symbol_field_mismatch",
        },
        {
            "description": "Das Pad-Netz (SRC_I) stimmt nicht mit dem im Schaltplan "
            "(/analog_inputs1/SRC_I) angegebenen Netz \u00fcberein.",
            "items": [
                {
                    "description": "Durchsteckpad 1 [SRC_I] von D4",
                    "pos": {"x": 49.5, "y": 62.31},
                    "uuid": "d562384f-276f-4da1-bcad-e91c0616b4ff",
                }
            ],
            "severity": "warning",
            "type": "net_conflict",
        },
    ],
    "source": "pwm_attiny_tht.kicad_pcb",
    "unconnected_items": [],
    "violations": [
        {
            "description": "Freiraum-Versto\u00df (Zone Freiraum 0,3000 mm; tats\u00e4chlich 0,0000 mm)",
            "items": [
                {
                    "description": "Leiterbahn [AIN_V] auf F.Cu, L\u00e4nge 2,2281 mm",
                    "pos": {"x": 28.2965, "y": 56.6209},
                    "uuid": "aec5e537-b25c-45f7-96fb-050240acb3fd",
                },
                {
                    "description": "Zone [GND] auf F.Cu, Priorit\u00e4t 0",
                    "pos": {"x": 0.3, "y": 0.3},
                    "uuid": "7372a751-33ab-425d-82cb-3aa9dab5deac",
                },
            ],
            "severity": "error",
            "type": "clearance",
        },
        {
            "description": "Best\u00fcckungsdruck-Freiraum (Einschr\u00e4nkungen aus "
            "Platinenkonfiguration zum Best\u00fcckungsdruck Freiraum 0,1500 mm; "
            "tats\u00e4chlich 0,0000 mm)",
            "items": [
                {
                    "description": "Referenzfeld von R9",
                    "pos": {"x": 60.23, "y": 30.0},
                    "uuid": "e337794a-bf40-4d9f-9d65-a0c0b6e13136",
                },
                {
                    "description": "Rechteck von R7 auf F.Silkscreen",
                    "pos": {"x": 57.63, "y": 33.27},
                    "uuid": "eff944cc-8116-43f1-97f2-8730ae0fba39",
                },
            ],
            "severity": "warning",
            "type": "silk_overlap",
        },
        {
            "description": "Silkscreen clipped by solder mask",
            "items": [
                {
                    "description": "Referenzfeld von D4",
                    "pos": {"x": 47.38, "y": 58.5},
                    "uuid": "d08d5ef1-6fcb-4117-b6fb-efa70afa7e0f",
                }
            ],
            "severity": "warning",
            "type": "silk_over_copper",
        },
        {
            "description": "Best\u00fcckungsdruck durch Platinenkante abgeschnitten "
            "(Einschr\u00e4nkungen aus Platinenkonfiguration zum Best\u00fcckungsdruck "
            "Freiraum 0,1500 mm; tats\u00e4chlich 0,1322 mm)",
            "items": [
                {
                    "description": "Abschnitt auf Edge.Cuts",
                    "pos": {"x": 0.0, "y": 0.0},
                    "uuid": "46b50015-78c9-4f7f-9f6b-034ea02550b4",
                },
                {
                    "description": "Referenzfeld von U4",
                    "pos": {"x": 43.0, "y": 0.8},
                    "uuid": "35a4b502-1576-401f-b33e-747c597cfa3a",
                },
            ],
            "severity": "warning",
            "type": "silk_edge_clearance",
        },
    ],
}

COURTYARD_DRC_REPORT: dict[str, Any] = {
    "$schema": "https://schemas.kicad.org/drc.v1.json",
    "coordinate_units": "mm",
    "date": "2026-12-03T17:48:16",
    "ignored_checks": [{"description": "Footprint has no courtyard defined", "key": "missing_courtyard"}],
    "included_severities": ["error", "warning"],
    "kicad_version": "10.0.8",
    "schematic_parity": [],
    "source": "p.kicad_pcb",
    "unconnected_items": [],
    "violations": [
        {
            "description": "Courtyards overlap",
            "items": [
                {
                    "description": "Footprint R1",
                    "pos": {"x": 10.0, "y": 10.0},
                    "uuid": "00000000-0000-0000-0000-000000000001",
                },
                {
                    "description": "Footprint R2",
                    "pos": {"x": 10.0, "y": 11.0},
                    "uuid": "00000000-0000-0000-0000-000000000002",
                },
            ],
            "severity": "error",
            "type": "courtyards_overlap",
        },
        {
            "description": "PTH inside courtyard",
            "items": [
                {
                    "description": "Durchsteckpad 1 [<no net>] von R2",
                    "pos": {"x": 10.0, "y": 11.0},
                    "uuid": "a2d2130c-41f9-44fa-a830-f07b74a296ed",
                },
                {
                    "description": "Footprint R1",
                    "pos": {"x": 10.0, "y": 10.0},
                    "uuid": "00000000-0000-0000-0000-000000000001",
                },
            ],
            "severity": "error",
            "type": "pth_inside_courtyard",
        },
        {
            "description": "PTH inside courtyard",
            "items": [
                {
                    "description": "Durchsteckpad 2 [<no net>] von R2",
                    "pos": {"x": 20.16, "y": 11.0},
                    "uuid": "ba7036fd-cacc-4ec2-b378-c73327a5e22f",
                },
                {
                    "description": "Footprint R1",
                    "pos": {"x": 10.0, "y": 10.0},
                    "uuid": "00000000-0000-0000-0000-000000000001",
                },
            ],
            "severity": "error",
            "type": "pth_inside_courtyard",
        },
    ],
}

ERC_JSON = json.dumps(ERC_REPORT)
DRC_JSON = json.dumps(DRC_REPORT)
COURTYARD_DRC_JSON = json.dumps(COURTYARD_DRC_REPORT)
