# Capture register

Every capture in `captures/` is an original and must never be modified. For each new capture, add a row **before** analysing it:
filename, SHA-256 (`python -c "import hashlib,sys;print(hashlib.sha256(open(sys.argv[1],'rb').read()).hexdigest())" captures/<file>`),
and the experimental conditions as stated by the user (HUB open/closed, what was pressed, in what order, what was seen).
Conditions below are taken from the experiment labels/statements in this project's history; the modification time is the file's
timestamp on disk, not necessarily the capture time. Where the user has not described the conditions, the row says UNRECORDED rather than guessing (currently: the onboard capture below).

| File | Bytes | SHA-256 | File mtime (local) | Conditions |
|---|---:|---|---|---|
| A_RGB_SEQUENCE.pcapng | 1795108 | `966fb0e874cf7908f11654a7647cae9ac118c39b2351b9c7180eaff3ee93aa38` | 2026-12-05 06:40 | URX HUB, A key set red -> blue -> green in one capture (3 full AA 23 transactions) |
| D_RED.pcapng | 661812 | `b13e4ef9c28becd81cf67bdaa1d33267c8e5995265491eed0189c0bc51729f03` | 2026-12-05 06:45 | URX HUB, D key set red |
| ENTER_PURPLE.pcapng | 236620 | `7b2b169c754b9cabf3113b651c68dc7769456e3016fa63002570f480e108f7dc` | 2026-12-05 07:06 | URX HUB, Enter set AA00AA |
| E_GREEN.pcapng | 233840 | `856e851aa941590ad76fede0dd7d610e775cee4aeecc69cb1d3af8c48bc61a36` | 2026-12-05 07:13 | URX HUB, E set 00FF55 |
| F_YELLOW.pcapng | 402572 | `e02b1ab071fbf50990adc2f2fd5f558777e548ac27a8499abcef5cdeaacdb1ec` | 2026-12-05 06:47 | URX HUB, F key set yellow FFAA00 |
| G_CYAN.pcapng | 240064 | `5580b2f47bb808ff5999db5225dabdd148aa2b450cfb7812a940bbe274873005` | 2026-12-05 06:51 | URX HUB, G key set cyan |
| H_PURPLE.pcapng | 274528 | `ee2960658a1bb854c544ab24c7191796349fa7e195ef06f63b5a9aee235b08dc` | 2026-12-05 06:54 | URX HUB, H key set purple AA00FF |
| J_PINK.pcapng | 320432 | `207d1c43c92b2083324700a5ecb625f44330fbdf015f494a09088a893d79bca3` | 2026-12-05 06:56 | URX HUB, J key set pink FF00AA |
| K_ORANGE.pcapng | 314852 | `c3baca873cd73e10572b2c3b0c1a904eb08956670c320ef0e3c2ceabdda629a4` | 2026-12-05 06:58 | URX HUB, K key set orange FF5500 |
| L_MAGENTA.pcapng | 412188 | `b125c38f4ba801b9294210ea7cd48d3f5898dbe0f517f6c58a6db32999291654` | 2026-12-05 07:01 | URX HUB, L key set magenta |
| ONBOARD_A_AFTER_EDIT_HUB_READBACK.pcapng | 302224 | `36c54ddec15a2dda890ce9edf58c1e1874dddceaca5906d1473213edd06559fa` | 2026-12-05 08:30 | USER-STATED (2026-12-05): started with A blue; Fn+Shift editing; A selected; A clicked exactly 9 times; A blue again after the 9th click (start blue, 9 clicks, final blue). Intermediate colours and palette order UNKNOWN. Whether/when HUB was opened during this capture: stated intent was HUB read-back, but not otherwise recorded |
| ONBOARD_A_EDIT_HUB_STARTUP_CONTINUOUS.pcapng | 795528 | `4931e4c58eeeb6bea782ffcb59ca93f568c0ea77d5dab758cf322d3849d79edb` | 2026-12-05 08:35 | USER-STATED (2026-12-05): HUB fully closed before start; Wireshark started first; Fn+Shift editing; A selected; colour cycling performed; Fn+Shift exit; with capture still running HUB opened, waited for keyboard view to load, no colours/settings changed in HUB; capture kept running 5-10 s more. Click count, intermediate colours, FINAL colour of A: UNKNOWN for this recording (earlier '9 clicks, blue->blue' was stated for a different capture and is NOT assumed here); palette order UNKNOWN |
| ONBOARD_A_RED_HUB_READBACK.pcapng | 547608 | `3f2bd2fc615400c2ade260b54c01d9997bf601db0e65ce41a015d04a8844a9e9` | 2026-12-05 08:40 | USER-STATED (2026-12-05): HUB closed beforehand; Wireshark started before onboard editing; Fn+Shift editing; A selected; A initially blue (0000FF); A clicked exactly 4 times; LED went OFF (000000) at some point before reaching red; A ended RED (FF0000) as seen immediately before opening HUB; Fn+Shift exit; HUB opened with capture still running; no colours/settings changed in HUB. Other intermediate colours NOT observed/recorded; palette order UNKNOWN (red appears to follow off, not assumed). Whether A still looked red after HUB loaded: NOT stated (UNKNOWN) |
| ONBOARD_A_BASELINE_HUB_READBACK.pcapng | 661832 | `74f337b59ae1e866f3264280a302bc9e7ba1e0e4c3224ccd5b5cbefb050ad7ba` | 2026-12-05 08:29 | Intended as HUB start-up read-back before the onboard edit (name + user's description). Detailed conditions (A's colour at the time, HUB state at start) UNRECORDED; not inferred |
| ONBOARD_A_BLUE_9_CLICKS_HUB_READBACK.pcapng | 164848 | `4a2497e17ccc1264ef2f718e097d54040c38aaed23def033871fb5adce4f0c27` | 2026-12-05 08:26 | USER-STATED (2026-12-05): URX HUB closed at start; A key showing blue at start; Fn+Shift entered editing; A selected; A clicked 9 times; A showed blue again after the 9 clicks; Fn+Shift exited; then URX HUB opened and start-up allowed to complete; no colour intentionally changed in HUB. Intermediate colours and palette order NOT recorded (not inferred); capture start/stop timing relative to the steps UNKNOWN |
| ONBOARD_RGB_EDIT_A.pcapng | 700168 | `6ba32cf04b19d8f5d68e0cdc9b4f5b31bbf39d720ea04f36e0c858e3f6b453d8` | 2026-12-05 08:05 | USER-STATED (2026-12-05): URX HUB NOT open; onboard Fn+Shift editing, key A selected; A pressed once or twice (exact count UNKNOWN); timing UNKNOWN; colours seen during this capture UNKNOWN; keyboard NOT unplugged/replugged |
| Q_LIME.pcapng | 445716 | `5bfc935d5de4cab3c2c4fafed459da906ff6a181251f3edd0582784d7bd6c120` | 2026-12-05 07:08 | URX HUB, Q set 55FF00 |
| R_LIME_YELLOW.pcapng | 208400 | `a5a67e3426da74d1a5eb562b976682326000a8ae130bb141bd17bca5889519f6` | 2026-12-05 07:15 | URX HUB, R set AAFF00 |
| SEMICOLON_BLUE.pcapng | 306264 | `78b232d8f95acd628bcc7810637d821449be66cb86af89767e7282b1c3ea27b9` | 2026-12-05 07:03 | URX HUB, ; key set 00AAFF |
| S_BLUE.pcapng | 525088 | `9a8013ea7d3ce1925c6545255709d66a29a0ffa9ffc7d5aef316e15588f51d71` | 2026-12-05 06:42 | URX HUB, S key set blue (cumulative with earlier keys) |
| URX_ENUM_AND_ESC_HUB.pcapng | 909884 | `3d69527caaaa622f63156359a588bfbc447a9d2a5317e29f51ba405547fe5bca` | 2026-12-05 07:49 | Keyboard replug + full enumeration, then URX HUB start-up, then Esc set to #8000FF via HUB; user confirmed the colour changed and stayed purple |
| URX_ESC_RGB_TEST.pcapng | 897612 | `6e47e55338483b3c63d82a7e8d8ad90520401ee58d119c901c120f1d66f8ad31` | 2026-12-05 05:38 | URX HUB, Esc red/green/blue test; ABORTED capture (pipes cancelled after AA 23 chunk 1 in all 4 attempts) |
| W_MAGENTA.pcapng | 379036 | `437677ac545d81e2cc669186a9834df52fe03b833cd8dc03ef1cb650111d5435` | 2026-12-05 07:10 | URX HUB, W set FF00FF |

The first 17 hashes (all HUB/Esc captures) match the values recorded in Phase 1 / Phase 3B reports (verified when this register was created, 2026-12-05).
`ONBOARD_RGB_EDIT_A.pcapng` was found in `captures/` at register creation (file mtime 08:05); it is presumably the user's first passive capture of the onboard Fn+Shift editing, but its
conditions were **not** given to Claude. It has been hashed and registered only: **not analysed yet**. Needed from the user before analysis: HUB open/closed, exact key presses in order with approximate timing, colours seen, whether the keyboard was replugged.


**Update 2026-12-05:** conditions for `ONBOARD_RGB_EDIT_A.pcapng` supplied by the user (see row). Press count, timing and colours during this capture are UNKNOWN and must not be inferred. The 15-colour palette is user-**recalled**, with **cycle order unconfirmed** (not a verified sequence). All 18 file hashes re-verified unchanged this session.

**Update 2026-12-05 (second onboard capture):** `ONBOARD_A_BLUE_9_CLICKS_HUB_READBACK.pcapng` registered before analysis. All 18 pre-existing hashes re-verified unchanged.

**Update 2026-12-05 (controlled pair):** BASELINE and AFTER_EDIT registered before analysis; all 19 pre-existing hashes re-verified unchanged. Note the mtimes: BASELINE 08:29 is *newer* than the earlier BLUE_9_CLICKS capture (08:26); AFTER_EDIT 08:30.

**Update 2026-12-05 (continuous capture):** registered before analysis; all 20 pre-existing hashes re-verified unchanged.

**Update 2026-12-05 (red capture):** registered before analysis; all 21 pre-existing hashes re-verified unchanged.
