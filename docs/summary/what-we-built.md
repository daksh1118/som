# What we built

**In one sentence:** a safety checker that warns doctors when a patient's medicines could clash or cause harm, so a doctor can look again before prescribing.

The software is **built and tested on our computers**. It is **not yet used on real patients.**
What still has to happen before that is in the other file: `what-is-left.md`.

---

## The idea in 30 seconds

- A patient often takes many medicines at once. Some combinations are risky.
- When a doctor writes a new prescription, our system checks it against everything the patient already takes.
- If it spots a possible problem, it shows a **warning** with the reason and the source.
- **The doctor always decides.** The system never changes or blocks a prescription.

---

## What the system checks (14 checks)

For every new prescription, it looks for:

1. The **same medicine twice** (for example, under two brand names)
2. Medicines that **react badly together**
3. Medicines the patient is **allergic** to
4. Medicines that are risky with the patient's **illnesses**
5. Doses that are wrong for weak **kidneys**
6. Doses that are wrong for a weak **liver**
7. **Doses that are too high**
8. Medicines that are risky for **older people**
9. Too many medicines that cause **drowsiness and confusion**
10. Medicines that can upset the **heart rhythm**
11. Medicines that clash with recent **blood test results**
12. Medicines that are risky in **pregnancy or breastfeeding**
13. **Antibiotic** use that should be reviewed
14. **Too many medicines overall**

---

## The safety rules we built in

- **It never says "all clear" unless it is sure.** If a check could not run (for example, a lab result was missing), it says so clearly. It never stays quiet.
- **It never stops a doctor from prescribing**, even when the system itself is down.
- **Every warning shows its source**, so a doctor can see *why*.
- **AI only helps with wording.** The checks themselves follow fixed rules. AI only explains warnings in plain words (English, Hindi or Hinglish), and every explanation is double-checked against the facts before it is shown.
- **Patient data stays private.** It stays in India, is locked (encrypted), and never goes to outside AI companies.

---

## What doctors see (the app)

The app opens **inside the hospital's existing records system**. It has six screens:

| Screen | What it's for |
|---|---|
| Prescribing panel | Write orders and see warnings as you type |
| Warning details | Why it warned, the source, and a plain-language explanation |
| Override box | If the doctor disagrees, they pick a reason (it is recorded) |
| Medicine timeline | What the patient has taken over time |
| Rule updates | Pharmacists approve new medicine data (two people must agree) |
| Override report | How often each warning is ignored, by department |

---

## How our system logs in to the hospital's records

- Some work happens **with no doctor present**: re-checking a patient when a new lab result arrives, and saving warnings into the patient's record.
- For that, our system **logs in as itself**, using the standard way hospital record systems expect ("SMART Backend Services").
- It works like a **digital signature**:
  - our system keeps a **secret key** that never leaves our servers;
  - the hospital keeps the **matching public key**, which is only good for checking the signature;
  - each login proves who we are, and in return we get a **pass that lasts a few minutes**.
- Passes are **renewed automatically** before they run out. If the hospital cancels one early, we get a new one and try once more.
- If the login fails, a check still runs. It says **"patient history unavailable"** instead of silently missing warnings.
- Setup guide: `docs/operations/fhir-sign-in.md`

## Voice dictation (optional, switched off)

- A doctor presses **"Record dictation"** and **speaks** the order instead of typing it. A speech program on **our own servers** turns it into text.
- The doctor always **sees the text** and **confirms** each medicine before anything is checked.
- If the speech program is off or broken, the app simply says **"type the order instead"**.
- Recordings are **never saved**. Recording stops by itself after 2 minutes.
- The button only appears when the hospital has switched dictation on.

---

## Our own AI risk model (in "shadow mode")

- Our team can **train our own AI model** that guesses how likely a patient is to be **harmed by their medicines**.
- It works for **any medicine**, because it looks at the *type* of medicine, not the brand.
- It runs in **shadow mode**: every check gets a score that is **saved for study**. **No doctor sees it.**
- The warnings doctors see still come **only from the fixed rules**. The AI can't hide or change a warning.
- Each trained model comes with a **report card** (how accurate it was on cases it hadn't seen).
- A **comparison report** checks the model against **what really happened** to patients. It answers:
  - Were "high risk" patients really harmed more often?
  - Did the AI catch harmed patients that the rule warnings missed, or the other way round?
  - Small groups (fewer than 5 patients) are hidden, so no one can be recognised.
- Today it has only been trained on **made-up patients**, just to prove it works.
- How to train it: `docs/operations/risk-model-training.md`

---

## How we tested it

- **About 900 automatic tests** check the system works correctly. They all pass.
- **Over 330 example patient cases** check that each of the 14 checks gives the right answer.
- **"Break it on purpose" tests:** we switched off each connected system (patient records, AI, and others) while it was running. The system kept working safely and showed clear messages.
- **Real browser tests:** a computer program clicks through the app like a doctor would, including checks for people with disabilities (colour contrast, small screens).
- **Speed tests:** set up, but not yet proven on real hospital-grade computers (see the other file).

---

## Problems we found and fixed along the way

- When parts of the system were down, checks became **very slow** (sometimes over 10 seconds). Now they stay fast and show a message.
- A **background job** would have stopped working in the real setup. Fixed.
- The **record-keeping log** could only handle about 50 checks a second per hospital. Now it can handle many more.
- An early version of our research export would have **leaked a patient record number**. Our tests caught it and it is fixed.

---

## Privacy and record-keeping

- **Tamper-proof log:** every check, every time someone views a result, and every override is recorded in a log that cannot be secretly changed.
- **Old data clean-up:** a job that deletes data once it is past its keep-by date. It is **switched off** until our legal team says how long to keep data.
- **Patient requests:** we can export everything we hold about one patient, or delete it, when the hospital asks.
- **Research export:** we can produce a version of the data with names, record numbers and dates removed, so doctors can study how accurate the warnings are.

---

## Paperwork for regulators

We wrote the documents that health regulators and auditors expect. These include:

- what the product is for (and what it is not for)
- a list of what could go wrong and how we prevent it
- the security review
- privacy notes for India's data protection law (DPDP Act 2023)
- a first look at how India's medical device regulator (CDSCO) might classify the product

These are **drafts**. Experts still need to review them (see the other file).

---

## Where to find things

- Full technical reports: `docs/phase-reports/` (one per stage, 1 to 8)
- What's left to do: `docs/summary/what-is-left.md`
