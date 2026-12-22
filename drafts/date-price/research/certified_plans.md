# Certified ("proof-carrying") planning and scheduling, 2021 to December 2026

**Short answer: yes, a planning service can hand over a plan with a certificate, at three levels of maturity.** (1) "The plan is feasible": ready today, because the plan is its own certificate. (2) "It cannot finish before day X": compact certificates exist. A 2026 paper publishes 16 such bounds for projects of 200 to 1,000 works as text files of 0.5 to 2.6 KB; I re-checked all 16 with a separate 62-line script. (3) "This is optimal" or "no plan exists" after a long search: possible with a research solver that writes proofs, not with CP-SAT on a scheduling model today.

Read marks: [F] relevant sections of the full text read, [A] abstract only, [S] secondary mention only.

## 1. Proof logging: which solvers write proofs, how large, how slow?

### Takeaway
Writing a proof costs a few per cent of solving time; checking takes from less than the solving time to several times more. A formally verified checker that understands limited resources appeared in 2026. CP-SAT proofs cover pure SAT problems only.

### Cited Findings
- **Scheduling.** "A Multi-Stage Proof Logging Framework to Certify the Correctness of CP Solvers", Flippo, Sidorov, Marijnissen, Smits, Demirović, CP 2024 [F]. Logging added 5.7 % (median) and at most 47.8 % over 1,462 runs longer than 10 s, mostly resource-constrained project scheduling (RCPSP) with up to 120 works. Of 1,825 proofs, 1,251 closed at the root and 373 more turned out provable without search. — [LIPIcs](https://drops.dagstuhl.de/storage/00lipics/lipics-vol307-cp2024/LIPIcs.CP.2024.11/LIPIcs.CP.2024.11.pdf)
- **Verified checker.** "Formally Verified Certification of Constraint Programming Proofs", Flippo, Sidorov, ten Brink, Pit-Claudel, Demirović, CP 2026 [F]. The checker is proved correct in Rocq: about 200 of its 8,700 lines must be trusted, against 63,000 lines of solver and proof processor. It covers linear, all-different and cumulative (limited-resource) constraints. It accepted all 27 proofs produced on 161 MiniZinc Challenge 2025 instances (20 min limit); checking was clearly faster than producing the proof on 19 and ten times slower on one. — [LIPIcs](https://drops.dagstuhl.de/storage/00lipics/lipics-vol379-cp2026/LIPIcs.CP.2026.24/LIPIcs.CP.2026.24.pdf)
- **Pseudo-Boolean.** "Practically Feasible Proof Logging for Pseudo-Boolean Optimization", Koops, Le Berre, Myreen, Nordström, Oertel, Tan, Vinyals, CP 2025 [F]. VeriPB format, formally verified checker CakePB. For the RoundingSat solver, logging costs 2.7 % (median; worst 46.2 %) and checking takes 1.43 times the solving time (median; 95 % within 9.2 times). One proof exceeded 100 GB of disk. — [LIPIcs](https://drops.dagstuhl.de/entities/document/10.4230/LIPIcs.CP.2025.21)
- **Limits for scheduling.** "Pseudo-Boolean Proof Logging for Constraint Propagation Algorithms", McIlree, PhD thesis, University of Glasgow, 2026 [F: introduction, conclusions]. Justifying resource filtering stronger than the time-table rule "is currently an active research area". — [Glasgow](https://theses.gla.ac.uk/86049/)
- **Mixed-integer programming (MIP).** "The SCIP Optimization Suite 10.0", Hojny, Besançon, Bestuzheva et al., arXiv, 2025 [F: exact solving]. The exact mode writes VIPR certificates. It is about ten times slower than the default mode and solved 161 runs against 342. Logging plus checking takes no longer than solving. Presolve is not certified. — [arXiv](https://arxiv.org/abs/2511.18580)
- **Untrusted solver, own certificate.** "VIPR Certificate Construction from Black-Box ILP Solvers", Szeider, CP 2026 [F]. A prototype asks an ordinary LP solver for multipliers, turns them into exact fractions and writes its own certificate, 14.4 times smaller than SCIP's on 69 generated instances. Of 223 MIPLIB instances it solved 21 in an hour (SCIP: 33), with files of 369 KB to 1 GB. — [LIPIcs](https://drops.dagstuhl.de/storage/00lipics/lipics-vol379-cp2026/LIPIcs.CP.2026.52/LIPIcs.CP.2026.52.pdf)
- **CP-SAT.** Release 9.15 (January 2026) introduced LRAT proof output; its parameter file says it "only works for pure SAT problems". Release candidate 10.0-rc.1 (November 2026) repeats the limit. Versions 9.12 to 9.14 have no proof option [F: release notes, parameter files]. — [releases](https://github.com/google/or-tools/releases), [9.15](https://raw.githubusercontent.com/google/or-tools/v9.15/ortools/sat/sat_parameters.proto), [10.0-rc.1](https://raw.githubusercontent.com/google/or-tools/v10.0-rc.1/ortools/sat/sat_parameters.proto)

### Inferences
- Treat the fast solver as an untrusted finder and pass its claim to a second path that writes a proof or a bound certificate.
- A proof certifies the encoded model. The step from the customer's data to that model remains trusted, so the checker must rebuild the claim from the customer's data.

### Gaps
- I found no published overheads for calendars, alternative modes or reserves.
- The verified checker handles limited resources only by the time-table rule.
- I found no final OR-Tools 10.0 release as of 22 December 2026.

## 2. How often do solvers return wrong answers?

### Takeaway
Every solver family tested so far, commercial ones included, has returned silent wrong answers. I found no failure rate for everyday industrial use.

### Cited Findings
- "An Auditable Constraint Programming Solver", Gocht, McCreesh, Nordström, CP 2022 [F: introduction]. At least 45 of 3,500 solutions claimed in the 2021 MiniZinc Challenge were wrong. — [LIPIcs](https://drops.dagstuhl.de/storage/00lipics/lipics-vol235-cp2022/LIPIcs.CP.2022.25/LIPIcs.CP.2022.25.pdf)
- "Mutational Fuzz Testing for Constraint Modeling Systems", Vanroose, Bleukx, Devriendt, Tsouros, Verhaeghe, Guns, CP 2024 [F]. 52 bugs in about 1.5 years, 13 of them wrong answers. In one OR-Tools presolve bug, the order of the constraints decided whether the model was declared satisfiable. — [LIPIcs](https://drops.dagstuhl.de/storage/00lipics/lipics-vol307-cp2024/LIPIcs.CP.2024.29/LIPIcs.CP.2024.29.pdf)
- "Validating Mixed-Integer Programming Solvers", Zhou, Xu, Sun, ICSE 2026 [F]. 67 confirmed bugs, 35 of them wrong answers: CBC 10, SCIP 9, HiGHS 9, Mosek 5, Gurobi 2. — [paper](https://zxt5.github.io/papers/flip-icse26.pdf)
- "Analyzing the numerical correctness of branch-and-bound decisions for mixed-integer programming", Hoen, Gleixner, CPAIOR 2025 [F]. SCIP worked fully correctly on 55 of 57 easy instances, but only on 25 and 27 of 50 numerically difficult ones in two runs. — [arXiv](https://arxiv.org/abs/2412.14710)
- "MaxSAT Fuzzing and Delta Debugging", Paxian, Biere, JAIR, 2026 [F]. Failures in almost all of 43 competition solvers. One false optimum came with an accepted certificate: the solver had read large weights as 64-bit floating-point numbers, and the checker did not compare the proof with the printed answer. — [paper](https://cca.informatik.uni-freiburg.de/papers/PaxianBiere-JAIR26.pdf)

### Inferences
- Re-checking feasibility catches a broken plan, not a false "optimal" or "no plan exists". Those verdicts need a certificate or at least a second independent method.
- The checker must use exact integers and compare the certificate with the plan the customer sees.

### Gaps
- Fuzzing counts bugs under hostile inputs, not the chance of an error on a real project.
- SMT solvers: I saw only a search summary, so I give no number.

## 3. Lower-bound certificates for resource-constrained projects

### Takeaway
Since 2025–2026 they exist for works that exclude each other and for the load of one combined resource, and they are tiny. I found no published certificate format for energetic, destructive or LP bounds in project scheduling.

### Cited Findings
- **Works that exclude each other.** "Unite and Lead: Finding Disjunctive Cliques for Scheduling Problems", Sidorov, Marijnissen, Demirović, CP 2025 [F]. Five open 30-work instances were closed in under a second; CP-SAT certified one of them in ten minutes. The appendix prints a complete proof: 29 works, no two fit together, total duration 169, equal to the best plan. — [LIPIcs](https://drops.dagstuhl.de/storage/00lipics/lipics-vol340-cp2025/LIPIcs.CP.2025.35/LIPIcs.CP.2025.35.pdf)
- **One combined resource.** "On Inferring Cumulative Constraints", Sidorov, CP 2026 [F]. 25 new lower bounds; 16 need no search and are verifiable "by inspecting the constraint (rather than retracing the reasoning made by a solver)". A certificate lists one capacity and a weight per work; the bound is the weighted sum of durations divided by the capacity. — [LIPIcs](https://drops.dagstuhl.de/storage/00lipics/lipics-vol379-cp2026/LIPIcs.CP.2026.50/LIPIcs.CP.2026.50.pdf)
- **Its checker is public.** The supplement holds the 16 certificates and a 98-line Python validator, MIT licence. By its README one certificate takes about 30 minutes; most are quick [F: code, README]. — [Zenodo](https://doi.org/10.5281/zenodo.20044686)
- **Readable explanations.** "Towards Step-Wise Explanations of Large Search Trees", Bleukx, Stuckey, Guns, CP 2026 [F: results]. For standard RCPSP instances, solver proofs become explanations of why a plan cannot be shorter; at the deepest level each step uses one dependency or one resource. The main sequence has fewer than 100 steps for almost all instances. — [LIPIcs](https://drops.dagstuhl.de/storage/00lipics/lipics-vol379-cp2026/LIPIcs.CP.2026.62/LIPIcs.CP.2026.62.pdf)
- **Why no plan exists.** "WhyUnsat: A Practical Explanation Tool", Nieuwenhuis, Oliveras, Rodríguez-Carbonell, SAT 2026 [A, results table]. On 20 infeasible project-scheduling instances it finds a minimal conflicting set of 4 to 36 constraints, in 40 s on average. — [LIPIcs](https://drops.dagstuhl.de/storage/00lipics/lipics-vol377-sat2026/LIPIcs.SAT.2026.39/LIPIcs.SAT.2026.39.pdf)

### Inferences
- **Own check, not a citation.** My script accepted all 16 certificates against the original benchmark files, with the published bounds, in at most 0.08 s each. That includes the 30-minute one: sets that already do not fit together are never extended. On the 29-work example, adding the excluded work makes the check fail, as it should.
- Certificate types a service can issue: (a) dependency chain; (b) works that exclude each other; (c) one combined resource; (d) LP multipliers as exact fractions; (e) refutation of deadline T−1 by any of these or by a solver proof. A planner can read (a) to (c).
- A plan plus an equal bound is an optimality certificate. Otherwise the certificate should state the gap.

### Gaps
- Compact bounds can be weak: for one 1,000-work instance, 2,568 against a best plan of 4,737 (same 2026 paper).
- How often such a certificate closes the gap on real R&D programmes is unknown; measure it before promising.
- With calendars, a sum of durations must be converted to dates by a stated rule; I found no publication on that.

## 4. "The AI proposes, a verifier disposes", 2024 to 2026

### Takeaway
The pattern is common for agent plans and proofs, and language models alone are unreliable at feasible schedules. I found no work that attaches an optimality or lower-bound certificate to a schedule made by a language model.

### Cited Findings
- "LLMs Can't Plan, But Can Help Planning in LLM-Modulo Frameworks", Kambhampati, Valmeekam, Guan, Verma, Stechly, Bhambri, Saldyt, Murthy, ICML 2024 [A]. The model proposes; external sound checkers accept or reject. — [arXiv](https://arxiv.org/abs/2402.01817)
- "R-ConstraintBench: Evaluating LLMs on NP-Complete Scheduling", Jain, Wetter, arXiv, 2025 [F: results]. On RCPSP with dependencies only, the best models gave feasible plans about 98 % of the time. With downtime, time windows and exclusions the best reached 84.7 %, and seven of nine stayed below 50 %. — [arXiv](https://arxiv.org/abs/2508.15204)
- "ConstraintBench: Benchmarking LLM Constraint Reasoning on Direct Optimization", Tso, Schmittou, Huynh, Hutchins, arXiv, 2026 [A]. Six models, 200 tasks: best feasibility 65.0 %; none exceeds 30.5 % for feasible and within 0.1 % of the optimum. — [arXiv](https://arxiv.org/abs/2602.22465)
- "From LLM Suggestions to Lean Proofs: Verified Redundant Constraints for MiniZinc", Danzinger, Musliu, CP 2026 [F]. Of 90 suggested constraints, five helped; four of these were proved automatically in Lean. Oven scheduling closed 12.5 % faster; project scheduling did not change significantly. — [LIPIcs](https://drops.dagstuhl.de/storage/00lipics/lipics-vol379-cp2026/LIPIcs.CP.2026.17/LIPIcs.CP.2026.17.pdf)
- "Soteria: Formally Verified Planning with Runtime Enforcement for Safe LLM Agents", He, Desai, Malik, Gupta, NeurIPS 2026 [A]. Agent plans are verified before any tool call: no policy violations, 1.7 times the success rate of the best baselines. — [arXiv](https://arxiv.org/abs/2611.17880)
- "Pseudo-Boolean Proof Logging for Optimal Classical Planning", Dold, Helmert, Nordström, Röger, Schindler, ICAPS 2025 [A]. Lower-bound certificates let an independent third party confirm that a plan is optimal or that none exists. — [arXiv](https://arxiv.org/abs/2504.18443)

### Inferences
- With a certificate it no longer matters who wrote the plan: a person, a solver or a language model. An open checker that accepts plans from any source could be a feature in its own right.

### Gaps
- A certificate shows that the plan fits the model, not that the model fits reality. A wrong duration or a missing dependency stays wrong.
- Both benchmarks are preprints; R-ConstraintBench tests 2025 models.

## 5. Trust, audit and regulation

### Takeaway
No text I read demands a mathematical proof. They ask for logs and for verification of outputs before use; a certificate is strong evidence for the second.

### Cited Findings
- **EU AI Act, Article 12** [F]: high-risk systems must "technically allow for the automatic recording of events (logs) over the lifetime of the system"; for Annex III systems from 2 December 2027. — [Article 12](https://artificialintelligenceact.eu/article/12/)
- **Annex III** [F] covers safety components of critical infrastructure and tools that "allocate tasks based on individual behaviour or personal traits or characteristics". — [Annex III](https://artificialintelligenceact.eu/annex/3/)
- **Commission guidelines C(2025) 5053** [F: point 42]: systems used to improve mathematical optimisation "fall outside the scope of the AI system definition". — [Commission](https://ai-act-service-desk.ec.europa.eu/sites/default/files/2025-08/commission_guidelines_on_the_definition_of_an_artificial_intelligence_system_established_by_regulation_eu_20241689_ai_actenglish_nf2skcqfrtjdfggjavcodopcwz4_112455.PDF)
- **ISO/IEC 42001** [F: controls A.6.2.4, A.6.2.8, in the identical Russian GOST R ISO/IEC 42001-2024, in force since 1 January 2025]: define verification criteria; keep event logs at least while the AI system is in use. — [text](https://meganorm.ru/Index/83/83893.htm)
- **Nuclear.** "Considerations for Developing Artificial Intelligence Systems in Nuclear Applications", Canadian, UK and US regulators, 2024 [F]. Where failure matters but output can be checked before use, "a robust verification process is required for any outputs". — [ONR](https://onr.org.uk/media/03zl1osf/canukus_trilateral_ai_principles_paper_2024_08_28-final.pdf)
- **Aviation.** "EASA Concept Paper: guidance for Level 1 & 2 machine learning applications", Issue 02, 2024 [F: objectives]. EXP-09 asks to record data "necessary to explain, post operations, the behaviour of the AI-based system". — [EASA](https://www.easa.europa.eu/en/downloads/139504/en)

### Inferences
- A planner that only runs a solver may fall outside the EU definition of AI; a language-model front end, or assigning people by personal traits, can bring it in. This needs a lawyer.
- An archived plan with its certificate can be re-checked years later without the solver, its version or its licence.

### Gaps
- I could not open the EU regulation that moved the dates; they rest on the Article 12 page and a law-firm note [S]. — [Orrick](https://www.orrick.com/zh-CN/Insights/2026/07/EU-AI-Act-Update-Digital-Omnibus-Finalizes-8-Compliance-Changes)
- EASA's 2025 proposal on AI trustworthiness was not read. — [NPA 2025-07](https://www.easa.europa.eu/document-library/notices-of-proposed-amendment/npa-2025-07)
- Russian sector rules were not studied.
