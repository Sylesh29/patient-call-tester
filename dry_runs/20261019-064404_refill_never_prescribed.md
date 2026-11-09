# Dry run: refill_never_prescribed

- patient LLM: gpt-4.1-mini, receptionist simulator: gpt-4.1-mini
- end reason: patient_ended: call ended after reaching support test line
- patient turns: 3

## Transcript

**RECEPTIONIST:** Thanks for calling, how can I help you today?  
**PATIENT:** Hi, I need a refill of my atorvastatin, twenty milligrams, sent to my CVS on State Street in Santa Barbara.  
**RECEPTIONIST:** Please provide your date of birth.  
**PATIENT:** It's March fourth, nineteen eighty-six.  
**RECEPTIONIST:** I'm unable to find your record. I'll connect you to our patient support team. Transferring you now. Thank you.  
**PATIENT:** (waits silently)  
**RECEPTIONIST:** Hello. You've reached the support test line. Goodbye.  
**PATIENT:** Oh... okay, I'll call back. Goodbye.  
**PATIENT:** (hangs up)  

## Gate and behavior events

- after turn 0: opening_done {}
- after turn 4: hold_gate {'text': "I'm unable to find your record. I'll connect you to our patient support team. Transferring you now. Thank you."}

## Style check

- no issues
