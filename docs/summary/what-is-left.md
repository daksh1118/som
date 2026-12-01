# What is left to do

**In one sentence:** the software is built, but **it must NOT be used on real patients yet.** People still need to make decisions, doctors still need to review it, and it still needs a proper test on real hospital-grade computers.

Tick each box ☐ when it is done. Items are grouped by **who** needs to act.

---

## 🔴 Must be done before any real patient (blockers)

These are the most important. Without them, the system is **not safe or legal to use**.

- [ ] **Replace the practice medicine data with real, licensed data.**
  Today the system runs on *made-up* practice data (fake brand names). It is clearly labelled "not for clinical use".
  → *Who:* management (pick and buy a medicine-data supplier)

- [ ] **Doctors and pharmacists check every rule and example case.**
  All 330+ example cases are marked "waiting for clinical review".
  → *Who:* pharmacist + clinical safety officer

- [ ] **Rate every risk** in our "what could go wrong" list (how bad, how likely, and whether it is acceptable).
  → *Who:* clinical safety officer

- [ ] **Test the app with 5 to 8 real doctors** before launch.
  The key question: does anyone think "no warning" means "definitely safe"? (It doesn't.)
  → *Who:* a usability expert + doctors

- [ ] **Confirm what kind of medical device this is** with India's regulator (CDSCO).
  Our guess is a middle-risk class (B or C). An expert must confirm it.
  → *Who:* a regulatory affairs expert

- [ ] **Run the speed test on real servers.**
  The goal is 200 checks per second per server, each answered in under 0.3 seconds. Our laptop was too slow to prove this.
  → *Who:* tech team (needs the cloud account below)

- [ ] **Security check by an outside expert** (a "penetration test": someone tries to break in on purpose).
  → *Who:* an external security company

---

## 🟠 Decisions only management or legal can make

The tech team is **waiting** on these. Each one unblocks real work.

| ☐ | Decision | Why it matters |
|---|---|---|
| ☐ | **Which cloud company** (AWS is prepared; Azure or Google are possible) and where to store the software | Nothing can go live without this |
| ☐ | **How long to keep patient data** | The clean-up job stays off until this is decided |
| ☐ | **Is deleting a patient's data enough** if a scrambled code for them stays in the tamper-proof log? | Legal answer needed for privacy-law requests |
| ☐ | **Which AI model** to run on our own servers | Plain-language explanations need it (the system works without it, using standard text) |
| ☐ | **Which speech-recognition program** to run on our own servers (only if we want voice dictation) | Doctors could speak orders instead of typing (optional) |
| ☐ | **What harm our AI risk model should predict** (e.g. hospital admission or a fall within 30 days) | The model can't be trained on real patients until this is defined |
| ☐ | **Ethics approval and access to past patient records** for training the AI model | Real training data must be approved and de-identified first |
| ☐ | **Medicine-name dictionary service** (needs a licence) | Makes illness matching more complete |
| ☐ | **Login setup** with each hospital's records system | Doctors need to sign in through it |
| ☐ | **Register our system's own login** with each hospital's records system: they give us an ID, we give them our public key (the software for this is built) | Background re-checks and saving warnings to the record need it |
| ☐ | **Which hospitals and records systems** connect first | Each one needs a separate setup |
| ☐ | **App language**: English only, or also Hindi or others? | The screens are English today; explanations already come in Hindi too |
| ☐ | **Message system** for background re-checks | So warnings update when new lab results arrive |
| ☐ | **Ethics approval** for the accuracy study | Before research data leaves the hospital |
| ☐ | **How patient records from the national health network (ABDM) are labelled** | So records whose consent has expired are not used |

---

## 🟡 Tech team: first real run

Things we built but **could not fully test on our laptop**:

- [ ] First run of the **automatic build checks** (a few small fixes are expected)
- [ ] Build and scan the **app packages** (our laptop couldn't run this step)
- [ ] Set up a **test environment** (staging) and run the full speed test there
- [ ] Measure **how fast background re-checks happen** and **how fast AI explanations appear**
- [ ] One **timing test fails on our busy laptop**. Expected to pass on a normal machine; confirm it does.
- [ ] **Sign the app packages** (a digital stamp proving they weren't tampered with). Needs the cloud decision.
- [ ] Decide on the **database connection helper** (needed when many servers run at once)
- [ ] Turn on the **faster patient-record fetching** option per hospital, after checking that hospital's system supports it

---

## 🟢 Nice to have (not blocking)

- [ ] Manual testing with **screen readers** and **high zoom** (for users with disabilities)
- [ ] Translate the **app screens** into Hindi or other languages (if management decides to)
- [ ] **Our own AI risk model**: built and runs in shadow mode (nobody sees it). Still needed:
  - doctors agree **what harm it should predict**
  - **real, approved patient data** to train it on
  - run the **comparison report** (built) on real shadow scores for a few months, and doctors review it
  - only after that: decide **whether anyone should ever see it**
- [ ] **Voice dictation** for doctors (optional). It is **built, including the "record" button, and switched off**. Still needed:
  - management picks the **speech-recognition program** to run on our own servers
  - doctors test how well it understands Indian prescriptions (medicine names, accents) before it is switched on

---

## Quick status at a glance

| Area | Status |
|---|---|
| Building the software | ✅ Done |
| Automatic tests | ✅ Passing |
| Clinical review by doctors and pharmacists | ⏳ Not started |
| Real medicine data | ⏳ Waiting on supplier choice |
| Legal and regulatory sign-off | ⏳ Drafts ready, experts needed |
| Real-server speed test | ⏳ Waiting on cloud decision |
| Ready for real patients | ❌ **No**, not until the 🔴 list is done |
