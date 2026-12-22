# CORIO2 register reference

Generated from the driver registry by `pycorio2-driver functions --markdown`.

| Key | Function | Scope | Access | Range or values | Safety | Validation | Manual | Notes |
|---|---|---|---|---|---|---|---|---|
| `firmware_version` | `0x0D2` | system | read |  | read_only | read_observed: 0x23A (570) | p.53 SW (Software version) | Reported as a plain integer; how it maps to the displayed version is not confirmed. |
| `product_type` | `0x0C4` | system | read |  | read_only | read_observed: 118 | p.53 PT (Product type) | Timed out in the first standalone tests; the cause is unknown. |
| `board_type` | `0x0C2` | system | read |  | read_only | read_observed: 94 | p.53 BT (Board type) |  |
| `resolution_count` | `0x0D8` | system | read |  | read_only | read_observed: 68 | p.54 Resolutions | The manual's example screen shows 88. |
| `still_image_count` | `0x0D9` | system | read |  | read_only | documented | p.54 Number of Still Images / Testcards |  |
| `power_cycles` | `0x0D6` | system | read |  | read_only | read_observed: 67, then 68 | p.54 Power cycles | Timed out in the first standalone tests; the cause is unknown. |
| `firmware_updates` | `0x0DD` | system | read |  | read_only | read_observed: 3 | p.54 Firmware updates |  |
| `hours_in_use` | `0x0D7` | system | read | h | read_only | read_observed: 0x01629F (90783) | p.54 Hours in use | The observed value is large for hours; the unit is unconfirmed. |
| `board_temperature` | `0x0CD` | system | read | C | read_only | read_observed: 36 | p.54 Board temp. (deg.C) | Timed out in the first standalone tests; the cause is unknown. |
| `air_temperature` | `0x148` | system | read | C | read_only | read_observed: 30 | p.54 Air temp. (deg.C) |  |
| `regulator_temperature` | `0x147` | system | read | C | read_only | read_observed: 38 | p.54 Regulators temp.(deg.C) |  |
| `pld_temperature` | `0x111` | system | read | C | read_only | read_observed: 31 | p.54 PLD temp. (deg.C) |  |
| `fan_speed` | `0x0CE` | system | read | rpm | read_only | read_observed: 6272 | p.54 Fan speed (rpm) | Timed out in the first standalone tests; the cause is unknown. |
| `fan1_status` | `0x271` | system | read | 0 OK, 1 Fast, 2 Slow, 3 STOP | read_only | read_observed: 0, with a beep | p.54 Fan 1 status | Each read makes the C2-6104A beep once (2026-12-20), so it is refused unless the caller allows it. |
| `psu1_status` | `0x27F` | system | read | 0 Fault, 1 NoPower, 2 OK, 3 Missing | read_only | read_observed: 0, with a beep | p.54 PSU 1 status | Each read makes the C2-6104A beep once (2026-12-20), so it is refused unless the caller allows it. |
| `options_installed` | `0x264` | system | read |  | read_only | documented | p.55 Options installed or attached | Bit 15 is Ethernet. |
| `standby` | `0x281` | system | read_write | 0 Operating, 1 Standby | action (high impact) | documented | p.55 System STANDBY | Writing it changes the power state. Not part of the menu system. |
| `front_panel_lock` | `0x0FC` | system | read_write | 0 Unlocked, 1 Locked | action | documented | p.55 Front panel lock |  |
| `mode` | `0x109` | system | read | 0 Switcher, 1 Independent, 2 Dual PIP | read_only | documented | p.44 Top level / Mode | Dual-channel units only. Documented as adjustable; read only here. |
| `buzzer` | `0x0CB` | system | read_write | 0 Off, 1 On | reversible | documented | p.54 Buzzer | From the manual, not tried. Off also silences front-panel confirmations (p. 39). The manual does not say whether it outlasts a power cycle without Store. |
| `store_settings` | `0x0C8` | system | trigger | 1..1 | persistent | documented | p.54 Store | Stores the power-on settings and the macro 5 restore state. |
| `baud_rate` | `0x0AB` | system | read_write | 0 9600, 1 19200, 2 28800, 3 33600, 4 38400, 5 57600, 6 115200 | protected | documented | p.54 RS232 Baud rate |  |
| `emulate_button` | `0x24F` | system | trigger |  | protected | documented | p.55 Emulate button press | Payloads include power down and factory reset. |
| `preset_number` | `0x225` | system | read_write | 1..10 | selector | read_observed: 1 | p.44 Preset number | The function table gives 1-10; the specifications mention 50 presets. Unconfirmed. |
| `preset_load` | `0x226` | system | trigger | 1..1 | action (high impact) | documented | p.44 Preset load | Loads the preset chosen by preset_number. Which settings a preset holds is unverified. |
| `preset_store` | `0x227` | system | trigger | 1..1 | persistent | documented | p.44 Preset store |  |
| `preset_erase` | `0x228` | system | trigger | 1..1 | persistent | documented | p.44 Preset erase |  |
| `output_enable` | `0x170` | output | read_write | 0 Blanked, 1 Active | reversible (high impact) | read_observed: 1 | p.44 Output enable |  |
| `output_resolution` | `0x083` | output | read_write | 1..1000 | reversible (high impact) | read_observed: 5 | p.44 Output resolution | Selects an existing resolution database entry. It does not edit the entry. |
| `output_image_type` | `0x0E2` | output | read_write | 0 RGBHV, 1 RGBS, 2 RGsB, 3 YUV, 4 tlYUV, 7 tlRGB | reversible (high impact) | read_observed: 1 (RGBS) | p.44 Output image type | The manual says the value is remembered per resolution. |
| `output_image_type_digital` | `0x16C` | output | read_write | 0 RGBHV, 3 YUV | reversible | documented | p.45 Output image type digital |  |
| `lock_source` | `0x149` | output | read_write |  | reversible (high impact) | documented | p.44 Lock source (connector) | 0x10-0x1F RGB1-16, 0x30 CV, 0x40 YC, 0x50 SDI, 0xD0 OUT, 0xF0 TC |
| `lock_h_shift` | `0x14A` | output | read_write | -4096..4096 | reversible | documented | p.44 Lock H Shift |  |
| `lock_v_shift` | `0x14B` | output | read_write | -4096..4096 | reversible | documented | p.44 Lock V Shift |  |
| `hdcp_required` | `0x233` | output | read |  | read_only | documented | p.45 HDCP required | Documented as adjustable; read only here. |
| `hdcp_status` | `0x234` | output | read | 0 Unavailable, 1 Supported, 2 Active, 3 Repeater supported, 4 Repeater active, 5 No display | read_only | documented | p.45 HDCP status |  |
| `output_standard` | `0x101` | output | read_write | 0 NTSC/PAL, 1 PAL-M/PAL-N, 2 SECAM | reversible | documented | p.45 Output Standard |  |
| `window_source` | `0x082` | window | read_write |  | reversible (high impact) | read_observed: 0x11 (RGB2) on window A | p.46 Program source / Window source (connector) | 0x10-0x1F RGB1-16, 0x30 CV, 0x40 YC, 0x50 SDI, 0xD0 OUT, 0xF0 TC |
| `source_resolution` | `0x0F8` | window | read |  | read_only | read_observed: 10 on window A | p.46 Source resolution | The detected input timing's database entry. The source sets it, not the driver. |
| `window_enable` | `0x12B` | window | read_write |  | reversible (high impact) | read_observed: 1 on window A | p.46 Window Enable |  |
| `zoom` | `0x086` | window | read_write | 100..1000 % | reversible | documented | p.46 Zoom level % |  |
| `zoom_h` | `0x103` | window | read_write | 100..1000 % | reversible | write_observed: 132, set 137, restored 132, both seen on screen | p.46 Zoom level H % | Used only in Advanced aspect adjust mode. |
| `zoom_v` | `0x105` | window | read_write | 100..1000 % | reversible | write_observed: 127, set 132, restored 127, both seen on screen | p.47 Zoom level V % | Used only in Advanced aspect adjust mode. |
| `aspect_ratio_in` | `0x107` | window | read |  | read_only | documented | p.47 Aspect ratio in | Documented as 0.1:1-9.99:1; the payload scaling is unconfirmed. |
| `pan_h` | `0x09F` | window | read_write | 0..100 % | reversible | documented | p.47 H/V zoom pan % (H) |  |
| `pan_v` | `0x0A0` | window | read_write | 0..100 % | reversible | documented | p.47 H/V zoom pan % (V) |  |
| `freeze` | `0x09C` | window | read_write |  | reversible | documented | p.47 Image freeze |  |
| `crop_h` | `0x223` | window | read_write | 0..100 % | reversible | documented | p.47 H/V crop % (H) |  |
| `crop_v` | `0x224` | window | read_write | 0..100 % | reversible | documented | p.47 H/V crop % (V) |  |
| `h_shift` | `0x0AD` | window | read_write | -4096..4096 | reversible | write_observed: Read 72, set 82, read back 82, restored 72; front-panel changes reported | p.47 H/V out shift (H) |  |
| `v_shift` | `0x0AE` | window | read_write | -4096..4096 | reversible | write_observed: 5, set 10, restored 5; the restore was seen | p.47 H/V out shift (V) |  |
| `shrink` | `0x087` | window | read_write | 10..100 % | reversible | documented | p.47 Shrink level % |  |
| `shrink_h` | `0x104` | window | read_write | 10..100 % | reversible | write_observed: 100, set 80, restored 100; seen with shrink on | p.47 Shrink level H % | With shrink_enable off it reads back but the picture does not change. Used only in Advanced aspect adjust mode. |
| `shrink_v` | `0x106` | window | read_write | 10..100 % | reversible | write_observed: 100, set 80, restored 100, with shrink on | p.47 Shrink level V % | Not written with shrink_enable off. Used only in Advanced aspect adjust mode. |
| `shrink_enable` | `0x18E` | window | read_write |  | reversible | write_observed: 0, set 1 with both shrinks at 100, restored 0 | p.47 Shrink enable |  |
| `shrink_pos_h` | `0x0DA` | window | read_write | 0..100 % | reversible | documented | p.47 H/V shr. pos.% (H) |  |
| `shrink_pos_v` | `0x0DB` | window | read_write | 0..100 % | reversible | documented | p.47 H/V shr. pos.% (V) |  |
| `aspect_change` | `0x190` | window | read_write | 0 Normal, 1 Letterbox, 2 Pillarbox | reversible | read_observed: 0 | p.47 Aspect change |  |
| `aspect_adjust` | `0x102` | window | read_write | 0 Simple, 1 Advanced, 2 Pixel | reversible | read_observed: 1 (Advanced) | p.47 Aspect adjust | Advanced enables the separate H and V zoom and shrink levels. |
| `flicker_reduction` | `0x092` | window | read_write | 0 Off, 1 Low, 2 Med, 3 High | reversible | documented | p.47 Flicker reduction |  |
| `smoothing` | `0x0A1` | window | read_write | 0 Off, 1 Med, 2 High, 3 Auto | reversible | write_observed: 3, set 0, restored 3; no visible effect noted | p.47 Image smoothing |  |
| `flip` | `0x095` | window | read_write | 0 Off, 1 Horiz., 2 Vertical, 3 H & V | reversible | documented | p.47 Image flip |  |
| `temporal_interpolation` | `0x229` | window | read_write |  | reversible | documented | p.47 Temporal interpolation |  |
| `layer_priority` | `0x144` | window | read_write | 0..5 | reversible | documented | p.48 Layer priority | Other layers move automatically. |
| `transition_type` | `0x112` | window | read_write | 0 Cut, 1 Fade, 2 Wipe, 3 Push | reversible | write_observed: Wipe sent and acknowledged (docs/PROTOCOL.md) | p.52 Transition type |  |
| `take` | `0x11E` | window | trigger | 1..1 | action (high impact) | documented | p.46 Take |  |
| `aspect_correct` | `0x240` | source | read_write | 0 Fill, 1 Aspect, 2 H-fit, 3 V-fit, 4 1:1 | reversible | write_observed: Fill, Aspect, Fill on RGB2 only | p.50 Aspect correct | Per source (CHA 0x10-0x5F). Reportedly not retained across preset recall or power cycles. |
| `tl_left` | `0x0B6` | source | read_write | -100..100 | reversible | documented | p.50 TL pos. adj. (left) |  |
| `tl_top` | `0x0B7` | source | read_write | -100..100 | reversible | documented | p.50 TL pos. adj. (top) |  |
| `br_right` | `0x0DE` | source | read_write | -100..100 | reversible | documented | p.50 BR size adj. (right) |  |
| `br_bottom` | `0x0DF` | source | read_write | -100..100 | reversible | documented | p.50 BR size adj. (bottom) |  |
| `hdcp_advertise` | `0x237` | source | read |  | read_only | documented | p.50 HDCP advertise (DVI) | Documented as adjustable (CHA 0x10-0x1F); read only until validated. |
| `hdcp_status_dvi` | `0x238` | source | read | 0 Inactive, 1 Active | read_only | documented | p.50 HDCP status (DVI) |  |
| `rgb_input_type` | `0x0C1` | source | read_write | 5 CV/YC, 6 D-RGB, 8 Auto, 10 A-RGB, 11 D-YUV, 12 A-YUV, 13 CV, 14 YC, 15 B-RGB, 16 B-YUV, 17 B-CV, 18 B-YC | reversible (high impact) | documented | p.51 RGB input type |  |
| `on_source_loss` | `0x0A3` | source | read_write | 0 Show, 1 Freeze, 2 Blue, 3 Black, 4 Remove | reversible | documented | p.50 On source loss |  |
| `source_stable` | `0x22A` | source | read | 0 Unstable, 1 Stable | read_only | documented | p.51 Source stable (read only) | The manual gives no CHA range; addressed per source here. |
| `pixel_phase` | `0x091` | source | read_write | 0..31 | reversible | documented | p.51 Input pixel phase |  |
| `autoset` | `0x0FE` | source | trigger | 1..1 | action (high impact) | documented | p.50 Autoset |  |
| `image_to_adjust` | `0x081` | resolution | read_write | 1..1000 | selector | documented | p.53 Image to adjust | Selects the database entry the timing functions read. Shared with the front-panel menu. |
| `interlaced` | `0x0CA` | resolution | read_write |  | protected | documented | p.53 Interlaced | Timing database entry chosen by image_to_adjust. The manual says changes take effect instantly and are stored in non-volatile memory, so the driver never writes it. |
| `h_freq_coarse` | `0x0BE` | resolution | read_write | 10000..200000 Hz | protected | documented | p.53 H.freq.crse | Timing database entry chosen by image_to_adjust. The manual says changes take effect instantly and are stored in non-volatile memory, so the driver never writes it. |
| `h_freq_fine` | `0x0BF` | resolution | read_write | 10000..200000 Hz | protected | documented | p.53 H.freq.fine | Timing database entry chosen by image_to_adjust. The manual says changes take effect instantly and are stored in non-volatile memory, so the driver never writes it. |
| `h_active` | `0x096` | resolution | read_write | 64..2047 | protected | documented | p.53 H/V active (H) | Timing database entry chosen by image_to_adjust. The manual says changes take effect instantly and are stored in non-volatile memory, so the driver never writes it. |
| `v_active` | `0x097` | resolution | read_write | 64..2047 | protected | documented | p.53 H/V active (V) | Timing database entry chosen by image_to_adjust. The manual says changes take effect instantly and are stored in non-volatile memory, so the driver never writes it. |
| `h_start` | `0x08B` | resolution | read_write | 0..1023 | protected | documented | p.53 H/V start (H) | Timing database entry chosen by image_to_adjust. The manual says changes take effect instantly and are stored in non-volatile memory, so the driver never writes it. |
| `v_start` | `0x08C` | resolution | read_write | 0..1023 | protected | documented | p.53 H/V start (V) | Timing database entry chosen by image_to_adjust. The manual says changes take effect instantly and are stored in non-volatile memory, so the driver never writes it. |
| `clocks_per_line` | `0x08D` | resolution | read_write | 64..4095 | protected | documented | p.53 Clks/l | Timing database entry chosen by image_to_adjust. The manual says changes take effect instantly and are stored in non-volatile memory, so the driver never writes it. |
| `lines_per_frame` | `0x08E` | resolution | read_write | 64..2047 | protected | documented | p.53 Lines/f | Timing database entry chosen by image_to_adjust. The manual says changes take effect instantly and are stored in non-volatile memory, so the driver never writes it. |
| `h_sync` | `0x08F` | resolution | read_write | 8..1023 | protected | documented | p.53 H/V sync (H) | Timing database entry chosen by image_to_adjust. The manual says changes take effect instantly and are stored in non-volatile memory, so the driver never writes it. |
| `v_sync` | `0x090` | resolution | read_write | 1..1023 | protected | documented | p.53 H/V sync (V) | Timing database entry chosen by image_to_adjust. The manual says changes take effect instantly and are stored in non-volatile memory, so the driver never writes it. |
| `sync_polarity` | `0x094` | resolution | read_write | 0 ++, 1 +-, 2 -+, 3 -- | protected | documented | p.53 Sync polarity | Timing database entry chosen by image_to_adjust. The manual says changes take effect instantly and are stored in non-volatile memory, so the driver never writes it. |
