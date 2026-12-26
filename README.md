# Apt Referral Platform

**One place for a care team to turn a home-care referral into a completed visit.**

When a patient is referred for care at home, someone has to check the paperwork, find a clinician who is free, book the visit, and make
sure it happened. Today that work is often spread over phone calls, faxes and several systems. Things get lost, visits clash, and
patients wait.

This project brings those steps together in one shared workspace.

> [!IMPORTANT]
> **This is a working demonstration that uses made-up data. It is not ready for real patients.**
> Never put real patient information into it, or into any copy of it. No privacy agreement has been signed with any hosting company.
> See [what is and is not allowed](docs/safety-and-scope.md).

## Who it helps

| If you are a... | You can... |
| --- | --- |
| **Referral coordinator** | See what is waiting, what is missing, and what to do next |
| **Scheduler** | See clinicians who are free and suitable, and book without double-booking |
| **Visiting clinician** | See your visits, check in and out, and leave a short note, even if the connection drops for a while |
| **Supervisor** | See when a clinician has not checked out on time |
| **Privacy officer** | See the log of patient information that was sent out, and stop records from being deleted |

## How a referral moves through it

1. **It arrives** from the hospital or clinic that sent it.
2. **It is checked.** Missing or out-of-date paperwork is shown clearly. A referral cannot be booked until it is ready.
3. **A visit is booked.** The system suggests times that work. A person chooses one, and the partner's schedule has to confirm it.
4. **The visit happens.** The clinician checks in and out, and is followed until they have left.
5. **It is completed, or it goes back in the queue.** If a visit is cancelled or missed, the referral can be booked again.

People make the decisions. The system keeps a record of who did what and when.

## How the parts fit together

Follow the arrows from the top. Each numbered group has one job.

<!-- Edit this diagram in docs/architecture.md first, then copy it here. The automatic checks fail if the two differ. -->

```mermaid
flowchart TB
    subgraph PEOPLE["1 · People and sign-in"]
        Staff["Care staff"]
        Identity["Sign-in and permissions<br/>who may see or do what"]
    end

    subgraph DESK["2 · The daily work"]
        UI["Staff workspace<br/>the screens people use"]
        API["Front desk of the system<br/>checks every request"]
        Rules["Booking rules<br/>is the referral ready, who is free"]
    end

    subgraph RECORDS["3 · Records and follow-up"]
        DB[("Main records")]
        Outbox["To-do list<br/>work waiting to be done"]
        Worker["Background helpers<br/>send, retry and double-check"]
        Store[("Proof of what happened")]
    end

    subgraph PARTNER["4 · Outside partner"]
        EHR["Referral source<br/>hospital or clinic system"]
        Adapter["Translator<br/>reads only what is allowed"]
    end

    subgraph LEARNING["5 · Learning from past visits"]
        CDC["Copy of each change"]
        Warehouse[("Reporting records")]
        Science["Study data"]
        Evaluation["Test results<br/>and clinical review"]
        Registry["Approved prediction models"]
        Scoring["Prediction helper<br/>advice only"]
    end

    Telemetry["6 · Health checks and activity log<br/>private details removed"]

    Staff --> Identity
    Identity --> UI
    UI --> API
    Identity --> API
    API --> Rules
    Rules --> DB
    DB --> Outbox
    EHR --> Adapter
    Adapter --> Outbox
    Outbox --> Worker
    Worker --> EHR
    Worker --> Store
    DB --> CDC
    CDC --> Warehouse
    Store --> Warehouse
    Warehouse --> Science
    Science --> Evaluation
    Evaluation --> Registry
    Registry --> Scoring
    API --> Scoring
    Scoring --> API
    API --> Telemetry
    Worker --> Telemetry

    classDef people fill:#e8f1fb,stroke:#1e6fb8,color:#1b2a3a
    classDef desk fill:#e6f6f1,stroke:#1f8a70,color:#1b2a3a
    classDef records fill:#fff4e0,stroke:#d98200,color:#1b2a3a
    classDef partner fill:#f4f4f4,stroke:#777777,color:#1b2a3a,stroke-dasharray:5 5
    classDef learning fill:#f1ebfb,stroke:#6a3fb5,color:#1b2a3a
    classDef watch fill:#fdeaf0,stroke:#c2185b,color:#1b2a3a
    class Staff,Identity people
    class UI,API,Rules desk
    class DB,Outbox,Worker,Store records
    class EHR,Adapter partner
    class CDC,Warehouse,Science,Evaluation,Registry,Scoring learning
    class Telemetry watch

    style PEOPLE fill:#f6faff,stroke:#1e6fb8,color:#1e6fb8
    style DESK fill:#f4fbf8,stroke:#1f8a70,color:#1f8a70
    style RECORDS fill:#fffaf0,stroke:#d98200,color:#9a5b00
    style PARTNER fill:#fbfbfb,stroke:#777777,color:#555555
    style LEARNING fill:#f9f6fe,stroke:#6a3fb5,color:#6a3fb5
```

| Group | In plain words |
| --- | --- |
| **1. People and sign-in** | Staff sign in. What they can see and do depends on their job. |
| **2. The daily work** | The screens staff use, and the rules behind them. Every request is checked, every time. |
| **3. Records and follow-up** | The main records, plus helpers that send bookings and try again if something fails. |
| **4. Outside partner** | The hospital or clinic that sends referrals. **None is connected yet;** a stand-in is used for testing. |
| **5. Learning from past visits** | Looks for patterns, such as which visits may need extra support. It works from a separate copy of the records. |
| **6. Health checks and activity log** | Shows whether the system is healthy and who did what. Private details are left out. |

Engineers can find the technical name of each box in [the architecture document](docs/architecture.md).

## How it could run on Amazon Web Services (AWS)

This is a **proposal**. Nothing in the picture has been built.

[![Proposed AWS design: staff reach the app through a security check, and records stay in a locked private area](docs/aws-architecture.png)](docs/aws-architecture.png)

*Select the picture to see it full size. To change it, open [aws-architecture.drawio](docs/aws-architecture.drawio) in [draw.io](https://app.diagrams.net).*

What the design is meant to give you:

- **Safety.** Visitors pass a security check at the door. Patient records sit in a locked area with no direct link to the internet.
- **Staying open.** The app and its records run in more than one data center, so one failure should not stop the work.
- **Nothing lost.** Follow-up jobs wait in a line until they are done, and safe copies of the records are kept.
- **Paying for what you use.** The app can grow on busy days and shrink on quiet ones.

> [!NOTE]
> **A decision is still needed.** The project's written record names **Microsoft Azure**, not AWS, as the
> [chosen host](docs/governance/owner-decisions.md#hosting). The two need to agree before anyone sets up an account.
> The [detailed AWS design](docs/architecture.md#aws-deployment-and-ai-application-target-mapping-not-provisioned) is there for the technical team.

## What the computer may and may not predict

The system can estimate which visits might be missed, so staff can **offer extra help** such as a reminder call or a ride.

- It **never** decides who gets care, how urgent a patient is, or who goes first.
- Predictions are **hidden from staff** until an independent reviewer approves them. Nobody has yet.
- On made-up data, the current version is only a little better than assuming every visit carries the average risk.
  The [full results](docs/evaluation/model_card.md) are published here.

## Where things stand

| Working today, with made-up data | Not ready yet |
| --- | --- |
| Checking, booking, moving and cancelling visits | A real hospital, clinic or scheduling system |
| Stopping double-bookings and clashing edits | Real staff sign-in |
| Clinician check-in, check-out and notes | Saving unsent notes if the page is closed or reloaded |
| Late check-out alerts on screen | Calling or texting anyone about an alert |
| An activity log that shows if it has been altered | Checking a patient's contact choices and quiet hours before sending a notice |
| Rules for keeping and deleting records | Turning away referrals for children, or for people represented by someone else |
| A daily schedule that can be printed for outages | A live site, on AWS or anywhere else |

Before real use, named people have to approve 18 items, such as privacy agreements, clinical sign-off and a security test.
**All 18 are still open.** Software cannot approve them. See [the approval list](docs/human-gates.md) and
[the plan to get there](docs/roadmap.md).

This is an independent concept. It is not a copy of any employer's system, and it is not a certified medical device.

---

## For the technical team

<details>
<summary><b>Run it on your own computer</b> (made-up data only)</summary>

```powershell
# The service. Keep this window open.
cd backend
python -m venv .venv ; .\.venv\Scripts\Activate.ps1
pip install -e ../app/features -e ".[dev]"
pytest
uvicorn homereach.api.app:create_app --factory --reload
```

```powershell
# The staff screens. Use a second window, from the top folder of the project.
cd frontend
npm install
npm run dev
```

```powershell
# Optional: rebuild the prediction results. Use the same Python environment as the service.
cd app/science
pip install -e ../features -e ".[dev]"
pytest
python -m homereach_science.run --out artifacts
```

The settings are listed in [docs/configuration.md](docs/configuration.md).

</details>

<details>
<summary><b>What is in each folder</b></summary>

| Folder | What it holds |
| --- | --- |
| `frontend/` | The staff screens (React and TypeScript) |
| `backend/` | The service, its rules and its records (Python, FastAPI, PostgreSQL) |
| `app/science/` | The made-up data, the prediction model and its results |
| `app/features/` | The inputs the model uses, shared by `backend/` and `app/science/` ([why](docs/adr/0006-shared-feature-library.md)) |
| `docs/` | Design, plans, policies and step-by-step guides |
| `ops/` | Alert rules |
| `scripts/` | Test and practice-run tools |

</details>

| To find out... | Read |
| --- | --- |
| How it is designed | [Architecture](docs/architecture.md) and the [original design](home-reach-care-lab.docx) |
| What is done and what is not, item by item | [Traceability](docs/traceability.md) |
| What changed recently | [Changelog](CHANGELOG.md) |
| What to do when something goes wrong | [Step-by-step guides](docs/runbooks/README.md) |
| How to propose a change | [Contributing](CONTRIBUTING.md): work on a branch, open a pull request into `dev`, then release to `main` |
| How to report a security problem | [Security](SECURITY.md) |

The terms of use are in [LICENSE](LICENSE).
