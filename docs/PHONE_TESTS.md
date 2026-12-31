# Real-phone tests: SOS without a SIM

The backend has automated tests (`cd backend && python -m pytest`), and the beacon format has an Android unit test (`./gradlew testDebugUnitTest`). What follows can only be checked on real phones. Tick each case on at least two brands (for example Samsung and Xiaomi/Redmi/Realme, which kill background apps hardest).

## Setup

1. Run the backend where phones can reach it: deploy it, or use your laptop's Wi-Fi IP (`uvicorn app.main:app --host 0.0.0.0 --port 8000`) and set that address in the app under Settings, then Server.
2. In `backend/.env` set `PUBLIC_URL` to the same address, and `SMS_PROVIDER=fast2sms` with a key (or leave `log` and read the backend terminal).
3. Install the app from Android Studio. On the routes page, allow everything the protection card asks for: SMS, notifications, full-screen alerts, battery "Don't optimise", Bluetooth (nearby devices).
4. Use a teammate's number as the emergency contact.

## Cases

| # | Do this | Expected |
|---|---|---|
| 1 | Plan a trip, lock the phone, wait 6 minutes | Backend log shows a check-in about every 2 minutes |
| 2 | During a trip, turn on airplane mode for 12 minutes | The contact gets "phone stopped responding" with the live link; turning airplane mode off sends "back online" |
| 3 | Set reach-by 5 minutes from now and don't finish the trip | At reach-by + 15 minutes the contact gets "has not reached home"; the trip card showed the warning first |
| 4 | Tap **I'm safe, finish trip** after case 2 or 3 | The contact gets "is safe now" |
| 5 | Phone with **no SIM**, on Wi-Fi only: press SOS | Trip card said "No SIM: SOS goes over the internet"; the contact still gets the SOS SMS with the live link |
| 6 | During a trip, **pull the SIM out** (Wi-Fi on) | About 20-30 s later the contact gets "SIM card was removed"; check-ins every 30 s after that |
| 7 | Pull the SIM and put it back within 10 s | No SIM alert |
| 8 | Shake SOS with the app closed and the screen locked | Countdown, SMS from the phone, siren, and the SMS from the server (only one, not two) |
| 9 | Open the live link on the contact's phone | Map, time, battery, Call 112 and Directions; "trip ended" after finishing |
| 10 | **Bluetooth**: phone A with no SIM and Wi-Fi off; phone B on a trip with internet, within 20 m. Shake SOS on A | B shows "Someone nearby sent an SOS"; A's contact gets the SOS "passed on over Bluetooth" |
| 11 | Repeat 10 with B 60 m or more away, or behind walls | Note the distance at which it stops working |
| 12 | Turn off **Help others nearby** on B and repeat 10 | B does not relay |
| 13 | Leave a trip running for 1 hour with the screen off | Note battery used (Bluetooth scanning is in low-power mode) |
| 14 | Switch the phone off mid-trip | The contact gets "phone stopped responding" 10 minutes after the last check-in |

## Write down for each failure

Phone model, Android version, which case, what happened, and the backend log lines around that time.
