# 🧊 Cold-Chain Guardian

**When a fridge truck goes dark, we work out why, how urgent it is, and what to do — before the load spoils. And when we can see trouble coming, we act before it goes dark at all.**

Team **Empyrean** · Telstra IoT Fest 2026

---

## Project documents

- 📄 [Project overview (PDF)](docs/Cold-Chain-Guardian_Overview.pdf)
- 🗺️ [Architecture diagram (PNG)](docs/architecture.png)

---

## Table of Contents

1. [The Problem](#the-problem)
2. [Our Solution](#our-solution)
3. [Signature Feature: Planned Outage Pre-Cool](#signature-feature-planned-outage-pre-cool)
4. [How It Works](#how-it-works-signal--insight--decision--action)
5. [Two Signals: Tracker + Driver's Phone](#two-signals-tracker--drivers-phone)
6. [Telstra APIs Used](#telstra-apis-used)
7. [Architecture](#architecture)
8. [Decision Logic](#decision-logic)
9. [Spoilage Risk Model](#spoilage-risk-model)
10. [The AI Agent (Network Detective)](#the-ai-agent-network-detective)
11. [Sandbox Constraints & How We Handle Them](#sandbox-constraints--how-we-handle-them)
12. [Demo Video Scenario](#demo-video-scenario)
13. [Impact](#impact)
14. [Tech Stack](#tech-stack)
15. [Project Structure](#project-structure)
16. [Getting Started](#getting-started)
17. [Tests](#tests)
18. [Simulated vs Real](#simulated-vs-real)
19. [Ideas to Extend Telstra's APIs](#ideas-to-extend-telstras-apis)
20. [Team](#team)

---

## The Problem

Fridge trucks carry things that go bad when they get warm — vaccines, medicine, fresh food. Each truck has an IoT tracker (with its own SIM) that keeps checking in with temperature and status.

Sometimes a tracker **stops checking in**. When that happens, the ops team doesn't know:

- Is the truck just in a spot with **no coverage**?
- Is the **tracker or its power** broken?
- Has the truck gone **somewhere it shouldn't** (wrong route, breakdown, theft)?

While people call around trying to figure it out, the clock is ticking. A vaccine load can be ruined in a few hours if the fridge fails, and once it's spoiled, it's thrown away.

**Today, a silent truck is a guessing game. We turn it into a decision.**

---

## Our Solution

Cold-Chain Guardian watches the whole fleet and does two jobs:

**Before trouble (proactive)**
- Checks each truck's upcoming route against Telstra's **planned outages** and warns ops to **pre-cool** or adjust before the truck loses coverage.

**When a truck goes dark (reactive)**
1. **Notices** the tracker has gone silent.
2. **Figures out why** by combining the tracker's status with a second signal — the **driver's phone** — plus network health in the area.
3. **Works out how urgent it is** — chance the fridge has actually failed, worst-case time until the load is unsafe, and what the load is worth.
4. **Ranks every problem truck** so the team handles the worst one first.
5. **Takes action** — waits, calls the driver, flags a fault, escalates, or reroutes to the nearest depot.

An **AI agent** sits on top, explains each decision in plain English, and lets the ops team ask questions like *"Why is Truck 3 offline?"* or *"Which trucks hit a planned outage today?"*

---

## Signature Feature: Planned Outage Pre-Cool

The **Network Availability API** returns **planned outages** as well as current ones. That means we can see coverage gaps *before* a truck drives into them.

For every active truck, Guardian:

1. Looks at the suburbs/areas left on its route.
2. Checks them against planned outages from Network Availability.
3. If the truck will be inside a planned outage window, estimates how long it'll be out of contact.
4. Uses the risk model to decide what to do **now**, while we can still reach the truck.

> 🔔 **Truck 3** (Melbourne → Geelong) enters a planned outage in **Geelong West** in **26 min**, expected to be out of contact for ~2h 14m (planned maintenance, 5G). Load: insulin ($30,000), safe limit 8 °C.
> **Action:** Pre-cool to 3 °C now and confirm the driver has the backup contact number. Silence from Truck 3 during that window will be treated as *expected*, not an emergency.

This flips the problem around: instead of panicking when a truck goes quiet, we **already know why** — and the load is better protected going in.

**What we use from the planned outage response** (confirmed in sandbox):

| Field | How we use it |
|---|---|
| `start_timestamp`, `end_timestamp` | Does the truck's ETA in that suburb fall inside the window? |
| `duration` (seconds) | Expected time out of contact → compared with worst-case safe time |
| Root cause | Shown in the agent's explanation ("planned maintenance") |
| 4G / 5G | Which network is affected (shown in the alert and the agent's explanation) |
| `near_future` vs `far_future` | `near_future` → act now (pre-cool). `far_future` → plan ahead (route or delivery order). |

---

## How It Works: Signal → Insight → Decision → Action

| Stage | What happens | Example |
|---|---|---|
| **Signal** | Tracker goes silent. We check the driver's phone and the network in the area. | Truck 07's tracker stopped reporting 12 min ago. |
| **Insight** | We combine the signals to work out the *cause*. | Network in the area is healthy, driver's phone is reachable but **outside** the route area. |
| **Decision** | The risk model scores urgency; the agent picks the best action. | Load: vaccines (example value $42k). Worst case 2h 10m until unsafe. Priority: **HIGH**. |
| **Action** | Alert, call, reroute, escalate, or wait — and log it. | Call driver now. If no answer in 10 min, recommend redirecting to the nearest depot. |

---

## Two Signals: Tracker + Driver's Phone

**Why we need a second signal:** Location Retrieval and Location Verification find a device *through the network*. If the tracker's SIM has dropped off, the network can't find it either — at best we have its **last known location**. So the tracker alone can't tell us whether the truck is on route.

**The fix:** we also watch the **driver's work phone**. It's a separate device on a separate SIM, so it's a strong cross-check:

| Tracker | Driver's phone | Network at area | What it means |
|---|---|---|---|
| Dark | Reachable, **on route** | Healthy | Truck is fine and moving → **tracker or power fault** |
| Dark | Reachable, **on route** | Outage | Phone still has signal, tracker doesn't → **patchy coverage or tracker fault** |
| Dark | Reachable, **off route** | Any | Truck is somewhere it shouldn't be → **something's wrong** |
| Dark | Unreachable | **Healthy** | Two devices gone silent with good coverage → **suspicious** |
| Dark | Unreachable | **Outage** | Just **no coverage** |

This also uses the location APIs the way they're designed to be used — on phone numbers.

**What "reachable" means:** we call Location Verification on the driver's number and read the result:

| Location Verification result | Our meaning |
|---|---|
| `TRUE` | Reachable, **on route** |
| `FALSE` | Reachable, **off route** |
| `PARTIAL` | Reachable, **at the edge of the route circle** → treat as on route for now, re-check next cycle. Two `PARTIAL`s in a row → treat as off route. |
| `422 UNABLE_TO_LOCATE` | **Unreachable** |

> 🔒 Privacy: driver location is only checked **while a delivery is active** and with the driver's consent as part of the job. We use Location Verification (a yes/no "is it in this area?") wherever possible instead of pulling an exact location.

---

## Telstra APIs Used

| API | What it tells us | How we use it |
|---|---|---|
| **IoT Loss of Connectivity** | Notifies us when a subscribed device drops off the network (subscription-based: create / list / get / delete) | At setup we **register every tracker SIM with `POST` subscriptions**. Its notification is the "went dark" trigger. (Sandbox doesn't send notifications, so the simulator stands in.) |
| **Network Availability** | Current **and planned** outages, looked up by **suburb + postcode** | Separates "no coverage" from "something's wrong", and powers **Planned Outage Pre-Cool** |
| **Beta Location Verification** | Is the driver's phone inside a given circle? | Checks if the truck is on route (route = chain of circles, min 1 km radius) and whether the phone is reachable (`422 UNABLE_TO_LOCATE` = unreachable). |
| **Beta Location Retrieval** | Where the driver's phone is | In production: distance to nearest depot for reroutes. (Sandbox returns a fixed location — see constraints.) |

**Why combining them matters:** any one API on its own just says "something happened". Together, they tell us *what* happened — that's the difference between an alert and a decision.

---

## Architecture

### System overview

![Cold-Chain Guardian architecture: signal, insight, decision, action](docs/architecture.png)

```mermaid
flowchart TB
    subgraph SIGNAL["1 · SIGNAL"]
        SETUP["Setup script<br/>(run once)"]
        SIM["Fleet Simulator<br/>trucks, temps,<br/>routes, phones"]
        subgraph TEL["Telstra IoT APIs (sandbox)"]
            LOC["Loss of<br/>Connectivity"]
            NA["Network<br/>Availability"]
            LV["Location<br/>Verification"]
            LR["Location<br/>Retrieval"]
        end
        REC[("Recorded /<br/>known answers<br/>(fallback)")]
    end

    subgraph INSIGHT["2 · INSIGHT"]
        PLAN["Outage Planner<br/>pre-cool warnings<br/>+ expected gaps"]
        FUS["Signal Fusion<br/>tracker + phone + network<br/>= 1 of 6 causes"]
        RISK["Risk Model<br/>time to unsafe<br/>+ $ at risk"]
    end

    subgraph DECISION["3 · DECISION"]
        RANK["Triage Ranker<br/>tier first, then score"]
        AG["Network Detective agent<br/>explains cause + action<br/>Groq → Gemini → offline<br/>no invented numbers"]
    end

    subgraph ACTION["4 · ACTION"]
        DASH["Ops Dashboard<br/>map, ranked actions,<br/>alerts, $ protected"]
        OPS(("Ops person<br/>Approve / Reject<br/>asks the agent"))
        LOG[("Decision log")]
    end

    NOTE["* Simulated: the sandbox doesn't send<br/>Loss of Connectivity alerts, so the<br/>Fleet Simulator stands in for them"]

    SETUP -->|"subscribe tracker SIMs"| LOC
    LOC -.->|"went-dark alert*"| FUS
    SIM -->|"truck state"| FUS
    SIM --> PLAN
    NA --> PLAN
    NA --> FUS
    LV --> FUS
    REC -.-> NA
    REC -.-> LV
    PLAN -->|"expected gaps"| FUS
    FUS --> RISK
    RISK --> RANK
    PLAN -->|"pre-cool warnings"| RANK
    RANK --> AG
    RANK --> DASH
    AG -.->|"checks as tools"| NA
    AG -.->|"checks as tools"| LV
    AG -.->|"checks as tools"| LR
    AG --> LOG
    LOG --> DASH
    DASH <--> OPS
    OPS -->|"approve / reject"| LOG

    style NOTE fill:#fff8e1,stroke:#e0c060,font-size:12px
```

### What happens when a tracker goes dark

```mermaid
sequenceDiagram
    participant SIM as Simulator / Tracker
    participant SYS as Guardian Backend
    participant LOC as Loss of Connectivity API
    participant NA as Network Availability API
    participant LV as Location Verification API
    participant AG as AI Agent
    participant OPS as Ops Team / Driver

    Note over SYS,LOC: Setup (once)
    SYS->>LOC: POST subscription for each tracker SIM
    LOC-->>SYS: Subscription created
    Note over SIM,SYS: Later, during a delivery
    LOC--)SYS: Loss of connectivity notification (production)
    SIM--)SYS: Same notification, simulated (sandbox)
    SYS->>NA: Outage at last known suburb + postcode?
    NA-->>SYS: Healthy / Current outage / Planned outage
    SYS->>LV: Is driver's phone inside current route circle?
    LV-->>SYS: TRUE / FALSE / PARTIAL / 422 UNABLE_TO_LOCATE
    SYS->>SYS: Cause + P(fridge failed) + worst-case time left + priority
    SYS->>AG: Ranked incident list
    AG->>AG: Pick action + write explanation
    AG->>SYS: Log decision (data/decision_log.jsonl)
    SYS->>OPS: Dashboard: cause, countdown, recommended action
    OPS->>SYS: Approve / Reject (reroutes and escalations)
```

### What happens before a planned outage

```mermaid
sequenceDiagram
    participant PLAN as Route Outage Planner
    participant NA as Network Availability API
    participant RISK as Risk Model
    participant AG as AI Agent
    participant OPS as Ops Team / Driver

    PLAN->>NA: Planned outages for areas left on each route (one lookup per suburb)
    NA-->>PLAN: near_future / far_future outages<br/>(start, end, duration, root cause, 4G/5G)
    loop Every tick, per online truck
        PLAN->>PLAN: Will the truck be inside an outage window? Minutes until it enters
    end
    PLAN->>RISK: Expected time out of contact
    RISK-->>AG: Is the load safe through the gap?
    AG->>OPS: Dashboard alert: "Pre-cool now" / "Swap route" / "No action needed"
```

### Components

| Component | Job |
|---|---|
| **Fleet Simulator** | 10 simulated trucks on two routes (Melbourne → Geelong, Melbourne → Footscray), with loads, temps and driver phones. Every route point has a **suburb + postcode**. Timed scenario events (`data/scenario.json`) stand in for Loss of Connectivity notifications (the sandbox doesn't send them), plus off-route, fridge-fail and pre-cool events. |
| **Route Outage Planner** | Checks upcoming route areas against planned outages and raises pre-cool warnings. |
| **Signal Fusion** | Combines tracker status, driver-phone location check, and network health to find the most likely cause. |
| **Spoilage Risk Model** | Chance the fridge has failed, chance the load is lost another way, and worst-case time until unsafe. |
| **Triage Ranker** | Scores and sorts all problem trucks by priority, and writes `data/incidents.json` with the warnings and simulated $ saved. |
| **Network Detective Agent** | LLM agent that investigates the top incidents with the Telstra APIs as tools, explains them in plain English, answers ops questions, and logs every decision to `data/decision_log.jsonl`. |
| **Simulated $ saved** | Value of loads protected: pre-cooled before a planned outage, or an approved reroute / escalation (`agent/savings.py`). |
| **Ops Dashboard** | Live map, ranked incident list, countdown timers, planned-outage warnings, Approve / Reject, and agent chat. Refreshes every 2 s. |
| **Demo runner** | `scripts/run_demo.py`: runs the whole loop, one simulated minute per tick. |

---

## Decision Logic

### Reactive: tracker has gone dark

| # | Driver's phone | Network at area | Most likely cause | Main risk | Default action |
|---|---|---|---|---|---|
| 1 | Reachable, **on route** | Healthy | **Tracker / power fault** | Spoilage | Call driver to check tracker and fridge display. |
| 2 | Reachable, **on route** | **Current outage** | **Patchy coverage or tracker fault** | Spoilage (low) | Message driver to confirm fridge temp. Wait for tracker to reconnect. |
| 3 | Reachable, **off route** | Any | **Something's wrong** — wrong turn, breakdown, diversion | Spoilage + security | Call driver now. Prepare reroute. |
| 4 | **Unreachable** | **Healthy** | **Suspicious** — both devices silent with good coverage | **Security** | **Pinned to top.** Escalate to ops + security immediately. |
| 5 | **Unreachable** | **Current outage** | **No coverage** | Spoilage (low) | Wait. Escalate if outage lasts longer than worst-case safe time. |
| 6 | Unreachable **or** on route | **Planned outage** (already flagged) | **Expected gap** | Spoilage (low) | No alarm — truck was pre-cooled. Watch for reconnect at end of window. |

Urgency can override any row: if the **worst-case time left** is shorter than the expected time to fix it, the system **acts now** (e.g. reroute to the nearest depot).

### Proactive: planned outage ahead

| Expected gap vs. worst-case safe time | Action |
|---|---|
| Gap is much shorter | No action, just mark the gap as expected |
| Gap is close to safe time | **Pre-cool now** + confirm driver has backup contact |
| Gap is longer than safe time | Pre-cool **and** suggest a different route or delivery order |

---

## Spoilage Risk Model

This is the data science core. Important: **a dead tracker doesn't mean a dead fridge.** So the model has two parts — how likely the fridge has failed, and how fast the load warms *if* it has.

### 1. Chance the fridge has failed — `p_fail`

Set by the cause from the decision logic (rule-based to start, learnable later):

| Cause | `p_fail` (starting assumption) | Why |
|---|---|---|
| No coverage (outage) | Low | Tracker is fine, it just can't talk |
| Expected gap (planned outage) | Low | Same, and we pre-cooled |
| Patchy coverage (phone on route, area in outage) | Low | Truck is moving normally; tracker likely just lost signal |
| Tracker fault (phone on route) | Medium | Could be the tracker alone, or a power fault that also killed the fridge |
| Off route | Medium | Breakdown is possible |
| Suspicious (both dark) | High | Unknown — assume the worst |

### 2. Worst case: how fast the load warms if the fridge has failed

Newton's law of cooling — the inside temperature drifts towards the outside temperature:

```
T(t) = T_out − (T_out − T_last) · e^(−k·t)
```

- `T_last` = last temperature we received
- `T_out` = outside temperature (weather data or assumed)
- `k` = how fast this truck/box warms up (assumed per truck type, learnable from history)

Time from the last reading until the load hits the safe limit `T_max` (e.g. 8 °C for vaccines):

```
t_unsafe = −(1/k) · ln( (T_out − T_max) / (T_out − T_last) )
```

**Worst-case time left** = `t_unsafe − time since last reading`

### 3. Edge cases

| Situation | What the formula does | How we handle it |
|---|---|---|
| `T_last ≥ T_max` (already over the limit) | Log of a value ≥ 1 → zero or negative time | **Already unsafe**: time left = 0, top priority, action = *check load / quarantine* |
| `T_out ≤ T_max` (cold day) | Log of zero/negative → undefined | Load **can't warm past the limit**, worst-case time left = ∞ → spoilage risk = 0. *Security risk still applies, so a suspicious truck is never buried.* (Vaccines also have a lower limit of 2 °C, so freezing risk could be added later.) |
| Time since last reading > `t_unsafe` | Negative time left | Treat as **possibly already unsafe** → top priority |

### 4. Best case vs worst case

We show both on the dashboard instead of one misleading number:

- **Best case** (fridge working): load stays safe, no countdown.
- **Worst case** (fridge failed): countdown to `T_max`.

We don't average them into one "expected time left", because if the fridge is fine the time left is unlimited and the average stops making sense.

### 5. Chance the load is lost another way — `p_loss`

Spoilage isn't the only way to lose a load. A stolen truck with a working fridge is just as bad. So we score **security risk** separately:

| Cause | `p_loss` (starting assumption) |
|---|---|
| No coverage / expected gap / patchy coverage | ~0 |
| Tracker fault (phone on route) | ~0 |
| Off route | Medium |
| Suspicious (both dark, healthy network) | High |

### 6. Priority score

Each cause sets `p_fail` and `p_loss` **once** (no multiplying two numbers from the same cause, so no double counting). Both terms are in **dollars at risk**, so they add up cleanly:

```
spoilage risk = p_fail × load value × urgency
security risk = p_loss × load value
score         = spoilage risk + security risk

urgency = min(1, H / worst-case time left)      H = response window, e.g. 2 h
```

- **Urgency** is between 0 and 1. It hits 1 when the load could spoil within the response window, and drops to 0 when the load can't spoil (cold day).
- **Load value** is the dollar value of the cargo.

**Ranking rules (tiers first, then score):**

1. **Tier 0 — already unsafe** (`T_last ≥ T_max`, or time left ≤ 0)
2. **Tier 1 — suspicious** (both devices dark, network healthy)
3. **Everything else**, sorted by `score`

Within a tier, trucks are sorted by `score`. So a suspicious truck on a cold day still sits near the top, even though its spoilage risk is 0.

> Stretch goal: replace the rule-based `p_fail` and `p_loss` with a small classifier (e.g. logistic regression / gradient boosting) trained on simulated incident history.

---

## The AI Agent (Network Detective)

The agent is the decision-making layer on top of the rules and the model.

**What it can do**

- Call the four Telstra APIs as **tools** to dig deeper when a case is unclear
- Pick the best action for each incident and **explain why in plain English**
- Handle **many trucks at once** and work down the ranked list
- Raise **pre-cool warnings** from planned outages
- Answer ops questions, e.g.
  - *"Why is Truck 3 offline?"*
  - *"Which trucks hit a planned outage today?"*
  - *"What happens if Truck 07 stays offline for another hour?"*

**Guardrails**

- Reroutes, escalations and anything for an unsafe load need **human approval** in the dashboard (Approve / Reject)
- Every decision is logged to `data/decision_log.jsonl`, with the approval when it comes
- The recommended action starts from the risk model's default action for that cause; quarantine is only allowed for a load that is already unsafe
- Numbers in an answer must come from a tool result; a reply that invents one is rejected
- Models are tried in order: **Groq** (`openai/gpt-oss-120b`) → **Gemini** → an **offline template**, so the dashboard always gets an answer

**Example agent output** *(values are made-up examples)*

> 🚨 **Truck 07 — HIGH priority**
> Tracker stopped reporting 12 minutes ago. The network around its last location is healthy, and the driver's phone is reachable but **outside** the planned route area. Load: vaccines (~$42,000). If the fridge has failed, about 2h 10m until unsafe.
> **Action:** Calling the driver now. If there's no answer in 10 minutes, I recommend redirecting to the nearest depot. [Approve reroute]

---

## Sandbox Constraints & How We Handle Them

The sandbox uses mock scenarios, so some things work differently from production. We design around them:

| Sandbox limitation | Our workaround |
|---|---|
| **Loss of Connectivity is subscription-only and doesn't send notifications in the sandbox** | We **really register the tracker SIMs** with `POST` subscriptions at setup (and list/delete them). The **simulator sends notification-shaped events** in place of Telstra's. In production, Telstra pushes them. |
| **Network Availability test suburbs (VIC)** | **Current outage:** Footscray (3011) → the demo's "no coverage" case. **Planned outage:** Geelong West (3218) → Truck 3's Melbourne → Geelong pre-cool run. |
| **Network Availability looks up by suburb + postcode** | Every simulated route point carries a **suburb + postcode**. |
| **Location Retrieval always returns Melbourne CBD for test numbers** | **On/off route comes from Location Verification.** Distances (e.g. to nearest depot) come from the **simulator**. |
| **Location Verification's result depends only on the phone number, not the circle we send** | We **script each scenario with test numbers** (below). The simulator picks which number a driver "has" at each moment. We still send real route circles so the same code works in production. |
| **Location Verification: min radius 1000 m, centre must be in Australia** | Route circles are **at least 1 km**. In production this means we catch **real detours**, not small wrong turns — fine for this use case, and we say so. |

**Location Verification test numbers**

| Test number | Result | Used for |
|---|---|---|
| Normal number (e.g. `+61412345678`) | `TRUE` | Driver on route |
| `+61400002001` | `FALSE` | Driver off route (Truck 07) |
| `+61400002002` | `PARTIAL` | Driver at the edge of the route |
| `+61400004224` | `422 UNABLE_TO_LOCATE` | Driver unreachable (Truck 09, Truck 05 in Footscray, Truck 3 in its planned outage) |

**Route model**

```
Depot ●──(○)──(○)──(○)──(○)──● Customer
          route modelled as overlapping circles
```

---

## Demo Video Scenario

A ~3-minute **recorded demo video** (plus a live run on Finale Day if we're selected), using a simulated fleet of **10 trucks** on two routes: Melbourne → Geelong and Melbourne → Footscray. `scripts/run_demo.py` runs one simulated minute per tick from 10:00, and the dashboard refreshes every 2 seconds.

1. **Normal running**: all 10 trucks on the map, on route. Five of them (T01, T02, T06, T08, T10) stay healthy and online the whole run.
2. **Pre-cool warnings** (minute 1): Geelong West has a recorded **planned maintenance (5G)** window, moved onto the sim clock. Every online truck heading into it gets a pre-cool warning.
3. **Pre-cools**: T08 at minute 4, Truck 3 at 5, T06 at 7, T01 at 10. *Loads protected* climbs **$0 → $12k → $42k → $60k → $115k**, and each tile shows its last change (e.g. *+$55k*).
4. **Trigger events**:
   - **Minute 10**: Truck 04's tracker dies and its fridge fails, but the driver's phone is on route → *tracker fault, call driver*
   - **Minute 12**: Truck 05 goes dark in **Footscray** during the current outage → *no coverage, wait*
   - **Minute 15**: Truck 07's tracker dies and the driver's phone is **off route** → *something's wrong, call driver, prepare reroute*
   - **Minute 18**: Truck 09's tracker **and** phone go silent with a healthy network → *suspicious, escalate to ops + security*
   - **Minute 22**: Truck 3 goes quiet **inside** its Geelong West window → *expected gap, no alarm*
5. **Triage**: the ranked list ends with Truck 09 (suspicious, pinned) first, then 07, 04, 3 and 05. Countdowns tick down every minute.
6. **Agent acts**: it investigates the top 3 whenever a truck's cause, tier or time band changes, and explains each one. Truck 07's reroute and Truck 09's escalation wait for approval.
7. **Approve**: the operator approves both. Each click shows a toast with that truck's simulated $ (e.g. *"✅ T07 Call driver now approved: +$42k protected"*), and *loads protected* goes up on the next tick. *(Simulated values.)*

Run it with `python -m scripts.run_demo --ticks 30 --speed 6` alongside the dashboard.

---

## Impact

### Why it matters

| | Figure | Source |
|---|---|---|
| Food wasted in Australia's cold food chain | **A$3.8 billion a year** | [Dept of Agriculture & Refrigerants Australia, 2020](https://www.agriculture.gov.au/sites/default/files/documents/study-of-waste-in-cold-food-chain-and-opportunities-improvement.pdf) |
| Where it goes wrong | Damage is **more likely in transport and handling** than in storage | Same study |
| What the study recommends | **Refrigerated transport monitoring** to track the vehicle fleet | Same study |
| Food lost globally to poor refrigeration | **526 million tonnes a year** (12% of global production) | [UNEP & FAO, 2022](https://www.unep.org/news-and-stories/press-release/amid-food-and-climate-crises-investing-sustainable-food-cold-chains) |
| Biopharma cost of temperature-control failures | **~US$35 billion a year** (industry estimate) | [IQVIA, 2019](https://www.aircargonews.net/?p=1023281) |
| Pharma product lost in transit | **US$2.5–12.5 billion a year** | [IATA](https://www.dhl.com/global-en/home/about-us/delivered-magazine/articles/2019/issue-3-2019/latest-cold-chain-iot-data-mining-solutions.html) |
| Australian vaccine standard | +2 to +8 °C, monitored **during transport** | National Vaccine Storage Guidelines: *Strive for 5*, 2025 |
| Regional coverage gaps | Government drive-testing **180,000 km of regional roads a year** to map black spots | [National Audit of Mobile Coverage](https://www.infrastructure.gov.au/media-communications/regional-communications-programs/better-connectivity-plan-regional-and-rural-australia/national-audit-mobile-coverage) |
| Cargo theft | **About three-quarters** of cargo thefts target trucks; food & beverage is the most stolen category | [TT Club & BSI, 2024](https://www.ttclub.com/news-and-resources/publications/article/bsi-consulting-and-tt-club-2024-cargo-theft-report/) |

### What Guardian changes

| | Without Guardian | With Guardian |
|---|---|---|
| Finding why a truck went silent | Phone calls, guesswork | Cause worked out automatically |
| Which truck to handle first | One alert at a time | One ranked list, worst first |
| Coverage gaps | Every outage triggers a call | Current and planned outages filtered out |
| Planned outages | Found out after the truck goes dark | Pre-cooled before it happens |

**Who benefits**

- **Pharma & health logistics** — vaccines and medicine stay safe
- **Food distributors** — less spoiled stock, less waste
- **Telstra** — a ready-made product on top of its IoT network APIs for the telematics market

---

## Tech Stack

| Layer | Tool |
|---|---|
| Language | Python 3.11 |
| Telstra API calls | `requests`, `python-dotenv` for keys |
| Simulation, fusion, risk model, ranker | Plain Python (`math`, `datetime`, `zoneinfo`) |
| AI agent | Groq `openai/gpt-oss-120b` (REST, `requests`) → Google Gemini (`google-genai`) → offline template. Optional local Ollama. |
| Dashboard | Streamlit, map with `pydeck` on free Carto basemaps (Voyager / Dark Matter) |
| State between components | JSON files in `data/` (written atomically), decision log as JSON Lines |
| Telstra APIs | TDev Sandbox (mock scenarios), with recorded responses in `data/recorded/` |
| Tests | `pytest` |

---

## Project Structure

```
cold-chain-guardian/
├── README.md
├── requirements.txt
├── .env.example              # API keys / tokens (never commit real ones)
├── data/
│   ├── trucks.json           # fleet: loads, values, safe temp limits, tracker SIM, driver phone
│   ├── routes.json           # routes as chains of circles (suburb + postcode)
│   ├── depots.json           # depot locations
│   ├── scenario.json         # demo: start positions and timed events per truck
│   ├── sample_incidents.json # sample incident list (shown until a run writes incidents.json)
│   └── recorded/             # recorded sandbox responses, used when a live call fails
├── simulator/
│   └── fleet_sim.py          # movement, temps, scenario events → fleet_state.json
├── telstra/
│   ├── client.py             # auth + token handling
│   ├── loss_of_connectivity.py
│   ├── network_availability.py   # current + planned outages
│   ├── location_retrieval.py
│   └── location_verification.py
├── core/
│   ├── outage_planner.py     # planned outage pre-cool
│   ├── fusion.py             # cause detection (tracker + phone + network)
│   ├── risk_model.py         # p_fail, p_loss, worst-case time left, default actions
│   ├── ranker.py             # tiers + score → incidents.json
│   └── files.py              # safe file replace (retries while the dashboard reads)
├── agent/
│   ├── tools.py              # Telstra APIs and incident data exposed as agent tools
│   ├── detective.py          # prompts, model chain (Groq → Gemini → offline), chat
│   ├── decision_log.py       # decision_log.jsonl + approvals
│   └── savings.py            # simulated $ saved
├── dashboard/
│   ├── app.py                # Streamlit UI
│   └── changes.py            # tile deltas and approval toasts
├── scripts/
│   ├── run_demo.py           # the whole loop, one simulated minute per tick
│   ├── record_na.py          # record Network Availability responses into data/recorded/
│   └── fake_fused.py         # sample fused state for working on one half alone
├── tests/                    # pytest
└── docs/
    ├── sandbox_notes.md      # TDev sandbox test numbers, suburbs, quirks
    └── Cold.docx             # project document
```

---

## Getting Started

### 1. Get Telstra sandbox access

1. Create an account at [dev.telstra.com](https://dev.telstra.com/auth).
2. In **Sandbox**, click **Create Key**.
3. Tick the 4 hackathon APIs.
4. Pick your key and click **Generate Token**.

### 2. Set up the project

```bash
git clone https://github.com/rojajoshi/cold-chain-guardian.git
cd cold-chain-guardian
conda create -n cold-chain python=3.11
conda activate cold-chain
pip install -r requirements.txt
cp .env.example .env      # Windows: copy .env.example .env
```

Then fill in `.env`:

| Key | What it's for |
|---|---|
| `TELSTRA_TOKEN` | Sandbox token from step 1 (lasts 60 min) |
| `GROQ_API_KEY`, `GROQ_MODEL` | First model for the agent (free tier, [console.groq.com](https://console.groq.com)); default `openai/gpt-oss-120b` |
| `LLM_API_KEY`, `LLM_MODEL` | Google Gemini, tried next (free tier, from AI Studio) |
| `LLM_FALLBACK_MODEL` | Optional extra Gemini models, comma-separated |
| `LLM_CHAT_PROVIDER` | Dashboard chat: `groq` / `gemini` for the cloud chain, or `ollama` with `OLLAMA_MODEL` for a local model |

**Works with an expired token:** when a live Telstra call fails, Network Availability uses the recorded responses in `data/recorded/`, and Location Verification falls back to the sandbox's known answers for the test numbers. `TELSTRA_TOKEN` must still be set (an old one is fine). With no LLM keys, the agent uses its offline template.

### 3. Run it

```bash
# terminal 1: the dashboard
streamlit run dashboard/app.py

# terminal 2: the demo, one simulated minute every 6 seconds
python -m scripts.run_demo --ticks 30 --speed 6

# or without any LLM calls (offline template)
python -m scripts.run_demo --ticks 30 --speed 6 --no-llm
```

Each run starts a fresh decision log (the last one is kept as `data/decision_log.prev.jsonl`).

---

## Tests

```bash
python -m pytest -q
```

329 tests pass, plus 5 live-API tests that are skipped unless asked for. The mocked tests never call Telstra or an LLM.

---

## Simulated vs Real

- **Real:** calls to the four Telstra sandbox APIs (with recorded fallbacks), the LLM calls, the fusion rules, risk model and ranking, the decision log, and the dashboard.
- **Simulated:** the trucks, their temperatures and routes, the "went dark" events (the sandbox doesn't send Loss of Connectivity notifications), the planned outage window moved onto the sim clock, and the **$ saved** figures.

---

## Ideas to Extend Telstra's APIs

Things we'd love Telstra's APIs to support next:

- **Route / corridor verification** — let Location Verification check a *path* (polyline + width) instead of a single circle, so we don't have to fake routes as circle chains.
- **Connectivity loss reason codes** — e.g. power loss vs. radio loss vs. SIM issue, straight from the network. This would make `p_fail` much more accurate.
- **Push events for Location Verification** — geofence breaches pushed to us instead of polled.
- **Outage restore estimates for current outages** — if not already returned, an expected restore time would sharpen the "wait or act" decision.

---

## Team

**Empyrean**

| Name | Role |
|---|---|
| Roja Joshi | Co-lead · Fleet simulator · Risk model + ranker · Network Availability + Location Retrieval wrappers · Outage planner · AI agent · Demo runner · Dashboard polish |
| Thenuli Jayasena | Co-lead · Telstra client · Location Verification + Loss of Connectivity · Signal fusion · Dashboard · Project document |

**Both:** pitch video + README

Built with help from **Claude Code**.

Built for **Telstra IoT Fest 2026**.
