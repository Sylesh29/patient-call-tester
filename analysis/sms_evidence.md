# SMS received by the caller ID during test calls

Pulled from the carrier's message log (SignalWire). These show whether texts the receptionist promised on calls were actually sent. Links are masked; the sender is the receptionist's SMS number.

## Mon, 19 Oct 2026 09:46:18 +0000  (from +15555550199)

```
Hi, this is Paige from [practice].
Here are your appointment details:
Date: 10/20/2026
Time: 10:00 AM
Location: 220 Athens Way Nashville, TN
Provider: Kelly Noble, MD

Feel free to text back here if you need to make any changes.
```

## Mon, 19 Oct 2026 11:16:07 +0000  (from +15555550199)

```
Tap the link below to update your insurance card for [practice] backup.

<link masked>
```

Matching calls:
- 09:46:18 UTC: during call `04_schedule_new` (patient asked for a text with the details at 02:23). The SMS matches the booking: 10/20/2026, 10:00 AM, Kelly Noble, MD.
- 11:16:07 UTC: during call `22_stress_long_pause`, about 5 s after "I've sent a text link to your number ending in 0123" (01:31).
