| call | scenario | duration | end reason | receptionist p50/p90 | coherent? | possible bot-side issues | receptionist observations |
|---|---|---|---|---|---|---|---|
| 21_stress_barge_in | stress_barge_in | 96 s | patient_ended: call ended after reaching test line | 3.12 / 4.07 s | (listen) | slow patient replies (p90 2.62 s) | slow reply 3.15 s at 00:21; slow reply 3.1 s at 00:43; slow reply 4.47 s at 01:12 |
| 22_stress_long_pause | stress_long_pause | 111 s | patient_ended: updated insurance process started | 2.31 / 3.17 s | (listen) | none | slow reply 3.52 s at 00:57 |
| 23_stress_real_person_unclear | stress_real_person_unclear | 183 s | receptionist_disconnected: CLIENT_INITIATED | 2.87 / 5.47 s | (listen) | long call (183 s); patient talked over receptionist at 02:43; slow patient replies (p90 3.04 s) | slow reply 3.3 s at 00:36; slow reply 3.21 s at 00:54; slow reply 6.09 s at 01:19; slow reply 5.21 s at 02:29; talked over patient at 02:43 |
| 24_stress_spanish | stress_spanish | 0 s | no_answer | None / None s | (listen) | short call (0 s) | none |
