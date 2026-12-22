# Fairness, honest estimates, delay attribution and learned preferences in planning several R&D projects

Read status: **[full]** whole paper; **[part]** abstract and selected sections; **[abstract]** abstract only; **[snippet]** abstract quoted in a search summary. "Build" and "Avoid" are my judgements, not findings.

## 1. How can projects with self-interested managers share people and test stands?

### Takeaway
Solvers reach good fair plans within seconds, but adding fairness usually removes the proof of optimality.

### Cited Findings
- The price of fairness (share of total benefit lost) is at most 1 − (2√n − 1)/n for proportional fairness, which generalises Nash bargaining, and 1 − 4n/(n+1)² for max-min: 25% and 36% for four projects (my arithmetic). Assumes a convex choice set and equal best outcomes. — [Bertsimas, Farias, Trichakis, "The Price of Fairness", Operations Research 59(1), 2011](https://doi.org/10.1287/opre.1100.0865) [part]
- A decentralised auction solved 140 public cases, up to 20 projects of 120 activities, in 170 s in total, with average project delay 24.77% below the next best decentralised method. Agents must report true valuations; "incentive compatibility remains an unsolved issue". — [Song, Kang, Zhang, Xi, "Decentralized Multi-Project Scheduling via Multi-Unit Combinatorial Auction", AAMAS 2016](https://personal.ntu.edu.sg/zhangj/paper/aamas16-song.pdf) [full]
- Departments sharing one resource, worst average completion minimised, 300 s limit. 2–3 time slots: all solved, price of fairness 0.03–0.08. 10–15 departments, 15–20 slots: 0–6 of 10 proven, price 0.11–0.16. 50 departments: none proven, gap above 60%. — [Freda, Nicosia, Pacifici, "Fair resource-constrained allocation of task-chains", IFAC-PapersOnLine 59-10, 2025](https://art.torvergata.it/retrieve/3c02c4ea-22f5-4880-a509-600fd675d9e8/1-s2.0-S2405896325009899-main.pdf) [full]
- Aircraft plant, 67.6 tasks per shift on average: 253 instances proven for "fewest teams", none once workload balance was added, yet imbalance fell to 6.2 minutes within 10 s. — [Bleukx et al., "Modeling and Explaining an Industrial Workforce Allocation and Scheduling Problem", CP 2025 and IJCAI 2026](https://www.ijcai.org/proceedings/2026/0917.pdf) [part]
- Fairness guaranteed over many periods can cost a worst-case factor between about n/2 and n for n clients. — [Hermelin et al., "Fairness in repetitive scheduling", EJOR 323(3), 2025](https://arxiv.org/abs/2112.13824) [part]

### Inferences
- **Build:** two plans side by side, "least total delay" and "least worst-project delay", each project measured against its own best finish without competitors. The price needs no optimality proof: if the solver bounds the best total delay within [L, U] and the fair plan totals F, the loss lies between F − U and F − L.
- **Build:** a fairness ledger across quarters, used as a weight, not a guarantee.
- **Avoid:** auctions between managers of one organisation. They protect data a central service already holds and leave honesty unsolved.

### Gaps
- No exact study of leximin (raise the worst-off project first, then the next), Nash bargaining or proportional fairness for shared-resource multi-project scheduling found. The 2011 bounds do not cover indivisible tasks.

## 2. How can managers be brought to give honest duration estimates?

### Takeaway
Padding is shown in the laboratory and reported by practitioners; rewarding accuracy alone increases it. Truthful payment schemes remain theory. Correcting estimates from past projects has the best field evidence, though it is loose and mostly about cost.

### Cited Findings
- 198 subjects: paying for accuracy alone, not accuracy plus speed, lengthened estimates by 50.8 s and the work by 24.3 s (about 15% and 7%, my arithmetic), without significantly better accuracy. — [Lorko, Servátka, Zhang, "Hidden inefficiency: Strategic inflation of project schedules", JEBO 206, 2023](https://mpra.ub.uni-muenchen.de/115047/) [full preprint]
- Professionals at five software companies pad for contingency, other tasks and quality. — [Matsubara et al., "Buying time in software development: how estimates become commitments?", arXiv 2021](https://arxiv.org/abs/2105.08018) [part]
- With private durations, classic VCG payments do not make honesty optimal. A payment tied to realised duration does, but needs money and an exact optimum (authors cite about 30 activities). No human test. — [Varakantham, Fu, "Mechanism Design for Strategic Project Scheduling", IJCAI 2017](https://www.ijcai.org/Proceedings/2017/0619.pdf) [part]
- A review of over 25 truth-telling mechanisms for unverifiable reports finds the evidence "limited and generally weak" and does not yet recommend them for business. — [Lehmann, "Mechanisms for belief elicitation without ground truth", arXiv 2025](https://arxiv.org/abs/2409.07277) [part]
- After Britain mandated corrections from past projects in 2003, average cost overrun was 5%, against 38% earlier; US projects missed their target probability by 17%. The 38% comes from another study and sample. — [Park, "Curbing cost overruns in infrastructure investment", EJTIR 21(2), 2021](https://journals.open.tudelft.nl/ejtir/article/view/5504) [part]
- On 52 real projects the same method worked for cost and time; more similarity criteria raised accuracy but shrank the comparison groups. — [Servranckx, Vanhoucke, Aouam, "Practical application of reference class forecasting for cost and time estimations", EJOR 295(3), 2021](https://ideas.repec.org/a/eee/ejores/v295y2021i3p1161-1179.html) [abstract]
- Internal prediction markets cut squared error by up to 25% against experts, but Google's were too optimistic about projects finishing on time. — [Cowgill, Zitzewitz, "Corporate Prediction Markets", Review of Economic Studies 82(4), 2015](https://business.columbia.edu/sites/default/files-efs/pubfiles/25925/CowgillCorporatePredictionMarkets.pdf) [part, 2013 draft]

### Inferences
- **Build:** beside each estimate, the firm's own spread of actual-to-planned ratios for similar work, with the group size.
- **Build:** never score managers on accuracy alone; show speed with it.
- **Avoid:** payment mechanisms, truth serums, and staff markets on their own deadlines.

### Gaps
- No field test of truthful mechanisms for R&D task durations found.

## 3. How can responsibility for a delay be divided?

### Takeaway
The Shapley rule (average added delay over all orders of blame) is well founded, and cheap for about a dozen causes once the plan's resource order is frozen. Practice disputes records and methods, so offer it as a management aid, not as proof.

### Cited Findings
- In precedence networks it is the only rule with consistency and other desirable properties. — [Bergantiños, Valencia-Toledo, Vidal-Puga, "Hart and Mas-Colell consistency in PERT problems", Discrete Applied Mathematics 243, 2018](https://mpra.ub.uni-muenchen.de/68973/) [part, preprint]
- With random durations, exact shares are "impossible in practise, even for a moderate number of activities". For 100 activities, sampling 1,000 orders took 1,033 s with 19% average error; 10,000 orders took 11,941 s with 6%. — [Gonçalves-Dosantos, García-Jurado, Costa, "Sharing delay costs in stochastic scheduling problems with delays", 4OR 18(4), 2020](https://arxiv.org/abs/2401.17337) [full preprint]
- A Shapley split of concurrent construction delay, in days and money, was shown on one real case. — [Huynh, Lucko, Eid, "Game Theory Approach for Concurrent Delay Analysis", J. Construction Engineering and Management 149(3), 2023](https://bvbvf1.bib-bvb.de/vufind/PrimoRecord/cdi_proquest_journals_2759936781) [snippet]
- A review of forensic delay analysis finds no consistent measuring approach, inadequate standardisation and contested credibility. — [Grzeszczyk, Sainati, Unterhitzenberger, "The Evolution of Forensic Delay Analysis", J. Legal Affairs and Dispute Resolution 16(1), 2024](https://eprints.whiterose.ac.uk/id/eprint/200336/) [part]
- A practitioner argues that experts diverge more over the use of schedule updates than over method (opinion, no data). — [Ramey, "Why delay experts differ", International Bar Association, 2026](https://www.ibanet.org/clint-september-2026-feature-5) [part]

### Inferences
- **Build (strongest idea here):** freeze the approved plan's order on each person and stand as extra precedence links. The shared-resource plan becomes an ordinary network, so the published rule applies. In my synthetic test (1,000 activities, 12 departments, single-capacity resources), all 4,096 replays gave exact shares in 0.05 s. Department shares need not equal the sum of activity shares.
- **Build:** a separate line, "avoidable by replanning": delay under the frozen order minus delay after the best replan, charged to no department.
- **Avoid:** precise percentages per activity, and use as legal evidence. Keep signed snapshots of plan and actuals.

### Gaps
- No published resource-constrained version, complexity proof or study of managers' acceptance found.

## 4. How can a planner's preferences be learned from few decisions?

### Takeaway
Trade-off weights need tens of answers or about 50 archived plans, provided the constraints are known. Learning constraints from yes/no answers takes hundreds to thousands.

### Cited Findings
- 30 people, puzzle explanations: after 10 comparisons the learned objective lost to a standard rule (25% against 52% of picks); after 30 it won (71% against 11%); 50 added little. — [Foschini et al., "Preference Elicitation for Step-Wise Explanations in Logic Puzzles", arXiv 2025](https://arxiv.org/abs/2511.10436) [part]
- Simulated users: 50 comparisons to get within 10% of the best configuration, 20 for a 10-stop route. No scheduling test. — [Defresne, Mandi, Guns, "Preference Elicitation for Multi-objective Combinatorial Optimization…", IJCAI 2025](https://www.ijcai.org/proceedings/2025/288) [full]
- Real chemical plant: 50 historical plans gave "reasonable prediction accuracy" with seven weights. Inventory cost, the only directly known financial cost, got weight zero, and a planner confirmed this. — [Dixit et al., "Uncovering expert objectives in production planning via inverse optimization", arXiv 2026](https://arxiv.org/abs/2608.07398) [part]
- "Even one natural language statement can outperform as many as 8-16 pairwise comparisons", mostly early on; a language model played the decision maker. — [Kobalczyk et al., "LILO: Bayesian Optimization with Natural Language Feedback", ICML 2026](https://arxiv.org/abs/2510.17671) [part]
- Language models turned stated meeting preferences into code with precision and recall above 90%, so errors remain. — [Lawless et al., "I Want It That Way", ACM TiiS 14(3), 2024](https://arxiv.org/abs/2312.06908) [part]
- Learning constraints took 590–786 queries for 10 jobs on 3 machines and 5,456–7,062 for 15 jobs on 11 ([Tsouros, Berden, Guns, "Guided Bottom-Up Interactive Constraint Acquisition", CP 2023](https://arxiv.org/abs/2307.06126) [part]). Later work cut job-shop queries by 40%. — [same authors, "Machine Learning-Guided Interactive Constraint Acquisition", JAIR 86, 2026](https://jair.org/index.php/jair/article/download/19524/27306/55376) [part]

### Inferences
- **Build:** "reject with a reason": the planner writes why, a language model proposes one typed rule or weight, the solver shows its price, the planner confirms.
- **Build:** "what your past plans say": weights learned from the archive, shown in plain words for correction.
- **Avoid:** discovering hard constraints by questioning; import them.

### Gaps
- No human study on accepted or rejected project plans found.

## 5. What do studies of joint human–machine planning show?

### Takeaway
People judge a plan better when they can try to improve it. Progress charts can raise trust in bad plans. Automatic "why not?" answers beat managers' own on speed and preference.

### Cited Findings
- Routing: shown solver progress, 13 of 28 people trusted a 30% worse solver more than the good one. In a second study, 0 of 10 with re-optimisation trusted a 15% worse solver more, against 5 of 10 without interaction. — [Liu, Marriott, Dwyer, Tack, "Increasing User Trust in Optimisation through Feedback and Interaction", ACM TOCHI 29(5), 2022](https://ialab.it.monash.edu/~dwyer/papers/trust.pdf) [full]
- Office-day schedules: ten managers needed 186–196 s per explanation, none complete or sound; the tool took about 1 s. 28 employees picked automatic explanations 55 to 29 and 51 to 33. — [Pozanco et al., "Explaining Preference-driven Schedules: the EXPRES Framework", ICAPS 2022](https://arxiv.org/abs/2203.08895) [full]
- "Why this, not that" answers for home energy schedules, 128 people: satisfaction rose significantly, measured understanding did not. — [Liu, McAreavey, Liu, "A User Study on Contrastive Explanations…", arXiv 2024](https://arxiv.org/abs/2409.13427) [full]
- 30 people: trust was 6.27 of 7 for an always-correct solver, 3.85 for a language model right half the time. Letting users refine its plan raised trust to 4.45 without better judgement (neither change significant). — [Chen et al., "Evaluating Human Trust in LLM-Based Planners", arXiv 2025](https://arxiv.org/abs/2502.20284) [full]

### Inferences
- **Build:** "try to beat this plan": the planner moves work, the solver re-solves and states the difference.
- **Build:** "why not?" answers in seconds, confirmed by an independent checker.
- **Avoid:** convergence charts or fluent chat as signs of quality. Show the proven gap.

### Gaps
- Small samples, mostly not project planners; no long-term field study found. The search quota ran out before I could check field data on managers overriding scheduling algorithms.
