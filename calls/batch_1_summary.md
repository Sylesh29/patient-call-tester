| call | scenario | duration | end reason | receptionist p50/p90 | coherent? | possible bot-side issues | receptionist observations |
|---|---|---|---|---|---|---|---|
| 03_office_hours | office_hours | 58 s | receptionist_disconnected: CLIENT_INITIATED | 2.38 / 2.39 s | (listen) | short call (58 s); slow patient replies (p90 3.39 s) | none |
| 04_schedule_new | schedule_new | 156 s | patient_ended: appointment booked and confirmed | 2.65 / 6.18 s | (listen) | slow patient replies (p90 2.59 s) | slow reply 8.05 s at 01:05; slow reply 4.31 s at 02:05 |
| 05_refill_routine | refill_routine | 108 s | receptionist_disconnected: CLIENT_INITIATED | 3.31 / 4.08 s | (listen) | none | slow reply 3.03 s at 00:21; slow reply 3.58 s at 00:32; slow reply 4.3 s at 00:41; talked over patient at 01:22; talked over patient at 01:26 |
