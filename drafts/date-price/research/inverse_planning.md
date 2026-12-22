# Inverse project planning: name a date, get the cheapest measures and a proof that nothing cheaper works

The link after each source shows what was read: **full** (the paper or its relevant parts), **abstract**, or **second-hand** (described elsewhere). Search closed on 22 December 2026.

In short: the question is old, minimal relaxations of real schedules have been computed, and one vendor now advertises a "mathematically optimal" way to a target date by shortening tasks. I found no publication or product that combines a priced menu of mixed measures, limited shared resources, a proven minimum and evidence a third party can check.

## What is solved on neighbouring problems, and at what size?

### Takeaway

Buying capacity for a fixed deadline is a well-mapped problem family. All published instances are closed only for the simplest variant, constant capacity for the whole project; with overtime or several modes, the proofs I found stop at 30–50 activities.

### Cited Findings

- **The same question, answered without proof.** "A metaheuristic solution approach for the time-constrained project scheduling problem" (Verbeeck, Van Peteghem, Vanhoucke, Vansteenwegen, Aghezzaf; OR Spectrum 39(2), 2017): "additional resources can be temporarily allocated to meet a given deadline" at minimum extra cost ([abstract](https://ideas.repec.org/a/spr/orspec/v39y2017i2d10.1007_s00291-016-0458-7.html)). "Time-constrained project scheduling" (Guldemond, Hurink, Paulus, Schutten; Journal of Scheduling 11(2), 2008) did this for overtime and hiring with a two-stage heuristic ([abstract](https://doi.org/10.1007/s10951-008-0059-7)).
- **Constant capacity.** "Mixed-integer linear programming and constraint programming formulations for solving resource availability cost problems" (Kreter, Schutt, Stuckey, Zimmermann; EJOR 266(2), 2018), with general time lags and calendars, CPLEX and the constraint solver Chuffed: "Our CP models close all open instances for resource availability cost problems from the literature" ([abstract](https://ideas.repec.org/a/eee/ejores/v266y2018i2p472-486.html)). A 2026 workshop paper still names it as state of the art ([full, Saupe, Montalbano, Nickel, PMS 2026, pp. 49–52](https://pms2026.sciencesconf.org/data/book_pms2026_en.pdf)).
- **Several modes and calendars.** "A branch-price-and-cut algorithm for multi-mode resource leveling" (Coughlan, Lübbecke, Schulz; EJOR 245, 2015) proves optima for instances with 50 jobs; a standard MIP solver closes 25 % of them ([full](https://www.or.rwth-aachen.de/files/research/publications/EJOR-branch-cut-and-price-leveling.pdf)). On the newer benchmark library, "most of the instances are challenging and further research is needed" ([abstract, Gerhards, OR Spectrum 42(4), 2020](https://ideas.repec.org/a/spr/orspec/v42y2020i4d10.1007_s00291-020-00595-9.html)).
- **Overtime.** "Profit-oriented scheduling of resource-constrained projects with flexible capacity constraints" (Schnabel, Kellenbrink, Helber; Business Research 11(2), 2018): Gurobi proved 270 instances with 30 activities within 1,800 s each, and none of 585 with 120. The optimum can lie outside the active and quasi-stable schedules that classical heuristics build ([full, 2017 working paper](https://diskussionspapiere.wiwi.uni-hannover.de/pdf_bib/dp-593.pdf)).
- **Rent by the month.** "Solution approaches for the multi-interval resource investment problem" (Henke, Wohlert, Zimmermann; PMS 2026, pp. 188–191) minimises the sum of peaks per interval, an objective its authors call novel. After 60 s Gurobi's average gap is 13.58 % at 50 activities and 23.79 % at 100 ([full](https://pms2026.sciencesconf.org/data/book_pms2026_en.pdf)).
- **R&D analogue.** "Scheduling tests in automotive R&D projects" (Bartels, Zimmermann; EJOR 193(3), 2009) minimises the number of experimental vehicles; exact only for small instances ([abstract](https://ideas.repec.org/a/eee/ejores/v193y2009i3p805-819.html)).

### Inferences

- Novelty cannot rest on "cheapest resources for a deadline". It can rest on mixed measures, several projects with calendars, and checkable evidence.
- A greedy dispatcher cannot back a minimality claim once overtime has a price: the optimum may be a schedule it never builds.

### Gaps

- Instance sizes in Kreter et al. are unverified (paywall). OpenAlex lists 51 citing works; no title claims newer exact records, but I did not read the abstracts.
- An exact branch-and-price for regular staff, overtime and temporary workers exists (Maenhout, Vanhoucke, Journal of Scheduling, 2016), known only [second-hand](https://biblio.ugent.be/publication/8574283/file/8574285.pdf); sizes unknown.

## Which explanation methods already return minimal changes?

### Takeaway

Weighted minimal relaxations with alternatives already work on laboratory schedules of several hundred tasks. None of the works read prices added capacity for a project programme or hands over a separately checkable proof of minimality.

### Cited Findings

- **Closest prior art.** "Investigating explanations of infeasibility for test laboratory scheduling problems" (Aliu; diploma thesis, TU Wien, 2025). For an infeasible laboratory schedule, an OR-Tools model finds relaxations of deadlines, release dates, modes and resource requirements, minimising their number, size and weight, and lists alternatives. Median time to the first one: 3 s for 89 tasks, 67 s for 408, 3,688 s for 616, 90,842 s for 867. It adds no capacity or overtime and uses no money prices ([full](https://repositum.tuwien.at/handle/20.500.12708/224986)).
- "Modeling and Explaining an Industrial Workforce Allocation and Scheduling Problem" (Bleukx, Boumazouza, Guns, Laage, Poveda; CP 2025): in aircraft manufacturing, a proven smallest set of constraints to drop takes 0.82 s on average. Dropping them loses 6.29 tasks; fine-grained rescheduling loses about one ([full](https://drops.dagstuhl.de/entities/document/10.4230/LIPIcs.CP.2025.6)).
- "Why Not? Solver-Grounded Certificates for Explainable Mission Planning" (Khan; arXiv, 2026) states the inverse problem for satellites: the "cheapest set of parameter modifications" that admits a rejected order. Its certificates explain rejections; corrections are checked by re-solving, on one 10-order instance ([full](https://arxiv.org/abs/2603.00469)).
- "Counterfactual Recourse Explanation for Sustainable Job-Shop Scheduling with Discrete Speed Scaling" (Salido, Pérez, Giret; 2026): CP-SAT finds the fewest operations whose speed must change to reach an energy target, up to 15×15 ([second-hand, the authors' dataset page](https://zenodo.org/records/18380960)).
- "Counterfactual Explanations via Inverse Constraint Programming" (Korikov, Beck; CP 2021) changes objective weights, not capacities, on single-machine instances of 5–15 jobs ([full](https://drops.dagstuhl.de/entities/document/10.4230/LIPIcs.CP.2021.35)).
- "OptiChat" (Chen et al.; arXiv, 2025) puts a language model in front of an optimisation model to diagnose infeasibility and answer sensitivity and counterfactual questions ([abstract](https://arxiv.org/abs/2501.08406)).
- **People.** "Human-Centred Feasibility Restoration" (Senthooran et al.; CP 2021) reports that showing only the minimum change left users "a very restricted set of choices", while full enumeration was "overwhelming" ([full](https://drops.dagstuhl.de/entities/document/10.4230/LIPIcs.CP.2021.49)). In a 128-person study, contrastive questions raised satisfaction ([full, Liu, McAreavey, Liu, arXiv, 2024](https://arxiv.org/abs/2409.13427)). In job-shop scheduling (N = 253), short rationales raised reliance but not trust ([abstract, Saßmannshausen et al., Ergonomics, 2026](https://doi.org/10.1080/00140139.2026.2634115)).

### Inferences

- "First minimal relaxation" and "first certificate" would both be false claims.
- Show two or three cheapest sets, not one.
- Beyond roughly 600 tasks a proof may take hours; limit the menu, or report a proven gap instead of "cheapest".
- Avoid the name "inverse planning": inverse optimisation normally starts from given decisions and seeks parameters that make them optimal ([abstract, Chan, Mahmood, Zhu, Operations Research 73(2)](https://doi.org/10.1287/opre.2022.0382)).

### Gaps

- Read these before claiming novelty; I could not open them: Lauffer and Topcu, "Human-Understandable Explanations of Infeasibility for Resource-Constrained Scheduling Problems" (2019); Zhang et al., multi-mode multi-project inverse scheduling by particle swarm ([Computers & Industrial Engineering, 2022](https://doi.org/10.1016/j.cie.2022.108148)).
- No controlled study of such advice with project planners was found.

## What is one more machine-day worth?

### Takeaway

Discrete schedules have no shadow prices. Recent work predicts or searches for the value of capacity rather than proving it.

### Cited Findings

- "Learning Sensitivity of RCPSP by Analyzing the Search Process" (Ménard, Quimper, Gaudreault; IJCAI 2020): a classifier predicts whether a capacity change moves the finish date, 91.14 % accurate on PSPLIB. There, 54 % of the changes tested had no effect; solving the training cases took 80 CPU-days ([full](https://www.ijcai.org/proceedings/2020/0162.pdf)).
- "Bottleneck Identification in Resource-Constrained Project Scheduling via Constraint Relaxation" (Nedbálek, Novák; ICORES 2025): heuristically chosen temporary capacity improved the target project in 35 of 40 instances. Modelling the relaxations as an optimisation problem is left to future work ([full](https://arxiv.org/abs/2504.07495)).
- "Resource Leveling: Complexity of a UET two-processor scheduling variant and related problems" (Bendotti, Brunod Indrigo, Chrétienne, Escoffier; arXiv, 2024): for unit tasks on two processors, the minimum overload is computable in polynomial time as a function of the deadline ([abstract](https://arxiv.org/abs/2406.08104)).

### Inferences

- The exact value of one more unit is the difference between two proven minima, so each answer costs a solve. Many will be zero, and two measures can be worthless apart yet decisive together: show thresholds, not a rate per day.

### Gaps

- No exact curve of finish date against capacity was found for realistic projects. "Sensitivity Analysis for Scheduling Problems" (Hall, Posner; Journal of Scheduling, 2004) is known only second-hand, through Ménard et al.

## Can the whole date-versus-cost curve be proven?

### Takeaway

Yes for time–cost trade-offs without shared renewable resources. I found no proven curve under renewable limits and calendars.

### Cited Findings

- "ε-constraint procedures for Pareto front optimization of large size discrete time/cost trade-off problem" (Aminbakhsh, Sönmez, Atan; EJOR 322(3), 2025): tests with up to 990 activities and nine modes; optimal fronts for serial networks above 200 activities for the first time ([abstract](https://ideas.repec.org/a/eee/ejores/v322y2025i3p753-769.html)).
- "A reduction tree approach for the Discrete Time/Cost Trade-Off Problem" (Van Eynde, Vanhoucke; C&OR 143, 2022): on 1,800 instances of 10–50 activities, the 1998 branch-and-bound gives the full curve for 99.50 % within an hour, the new method for 71.01 % ([full](https://backoffice.biblio.ugent.be/download/8744630/8745607)).
- "Decision Support and Optimization in Shutdown and Turnaround Scheduling" (Megow, Möhring, Schulz; INFORMS JoC 23(2), 2011) uses the curve in practice: an approximate curve first, then a detailed schedule for the chosen date ([abstract](https://doi.org/10.1287/ijoc.1100.0393)).

### Inferences

- A plan that meets date D also meets every later date, so minimum cost never rises as the date moves out. A bound proven at D holds for all earlier dates, a plan found at D for all later ones. Each solve therefore narrows its neighbours, and the staircase can be shown with proven upper and lower bounds before every step is closed.

### Gaps

- Çakır et al. on the resource-constrained variant ([Computers & Industrial Engineering, 2022](https://doi.org/10.1016/j.cie.2022.108201)) was not accessible.

## Do commercial tools prove minimality?

### Takeaway

One vendor claims an optimum for a narrower question; I found no published proof.

### Cited Findings

- ALICE Technologies, "Targeted Optimization": the user names a date, the tasks that may be shortened and a ceiling in 5 % steps. The tool "delivers a mathematically optimal result in minutes" that "touches the fewest tasks and applies the least acceleration necessary". The score counts tasks and days, not money; resources are optional ([vendor blog, 4 September 2026](https://blog.alicetechnologies.com/maximum-impact-minimum-disruption-a-guide-to-targeted-optimizationthe-fastest-path-to-schedule-acceleration-and-project-recovery)).
- Deltek Acumen 360 "runs a CPM simulation running hundreds of iterations, progressively accelerating the project towards a defined goal" ([online help 8.9](https://help.deltek.com/Product/Acumen/8.9/GA/S4%20Acceleration%20Tab%20Acumen%20360.html)).
- Solvers offer the building block: Gurobi's `feasRelax` minimises weighted violations of chosen constraints ([documentation 13.0](https://docs.gurobi.com/projects/optimizer/en/13.0/features/infeasibility.html)). Checkable proofs are also a separate, existing technique: logging overhead is "often less than 10%" ([abstract, Flippo et al., CP 2024](https://drops.dagstuhl.de/entities/document/10.4230/LIPIcs.CP.2024.11)).

### Inferences

- **New, if demonstrated:** one priced menu (extra unit, overtime, monthly rent, moved vacation, relaxed requirement) across several projects; a minimum backed by an independently checked plan at cost C* and a separately confirmed infeasibility just below C*; and the bounded date-versus-cost staircase.
- Honest wording: "cheapest among the listed measures, at the given prices, in this model".

### Gaps

- Vendor pages are marketing; no product was tested and the market was not surveyed systematically. Semantic Scholar refused most queries, so the novelty check rests on OpenAlex, arXiv and web search.
