# LLMs and AI agents combined with optimisation and project scheduling, 2023 to December 2026

Reading depth: [F] full text or its result sections, [A] abstract only, [S] secondary source. Figures are the authors' own measurements. RCPSP is the resource-constrained project scheduling problem; PSPLIB is its standard test library.

- **Proven on published tests:** what-if questions and conflict explanations over an existing model through typed functions or edits; a solver plus an independent checker; offline LLM search for fast scheduling rules.
- **Hype:** an LLM that builds the schedule itself; prose turned into an industrial model; "correct, because the agent has a solver tool".
- **Open:** LLM-written neighbourhoods inside CP-SAT; the effect on people who plan project portfolios; anything measured in Russian.

## 1. What do LLM-plus-solver papers show, how accurate are they, and where do they fail?

### Takeaway
With strong models, questions about an existing, trusted model are answered correctly in roughly 80 to 97% of cases; typed functions or edits make this reliable. Writing a new industrial-size model from text is unsolved: the best published result is 39%.

### Cited Findings

**What-if and explanation**
- GPT-4 editing solver code answered 93% of questions like its examples, 80 to 84% of unseen types and 59% without examples. Sometimes it "writes code that runs smoothly, but it may be totally wrong" — [Large Language Models for Supply Chain Optimization (OptiGuide), Li, Mellou et al., arXiv 2023](https://arxiv.org/abs/2307.03875) [F]
- Its successor in use at Microsoft reports about 90% accuracy and an estimated 23% less investigation time, with only common question types enabled — [Large Language Models for Supply Chain Decisions, Simchi-Levi, Mellou et al., book chapter, arXiv 2025](https://arxiv.org/abs/2507.21502) [F]
- 172 questions on 24 models: 88.9% correct with o3 (infeasibility diagnosis 89.7%, what-if 87.2%, "why not X" 78.4%). Without predefined functions diagnosis fell to 33% (o3) and 0% (GPT-4.1) — [OptiChat, Chen, Constante-Flores et al., arXiv 2025](https://arxiv.org/abs/2501.08406) [F]
- Typed edits against free code editing, 30 requests per case: 93 to 97% against 0% in supply chain; 63, 83 and 100% (gpt-4.1-mini, gpt-4.1, gpt-5) against 3, 27 and 33% in exam timetabling — [Democratizing Large-Scale Re-Optimization with LLM-Guided Model Patches, Ye, Deza et al., arXiv 2026](https://arxiv.org/abs/2605.18692) [F]
- When GPT-5.4 regenerated whole models instead of repairing single constraints, 90% solved to "optimal" but only 28% kept the correct objective — [ORLoopBench, Ao, Simchi-Levi, Wang, ICML 2026](https://arxiv.org/abs/2601.21008) [F]
- RCPSP: giving the LLM a graph of the conflicting constraints instead of a bare list raised the share of true reasons mentioned from 69% to 85%; computing it added a median 6.7% to solve time — [Constraint Reasoning and Large Language Models Join Forces, Lera-Leri, Bistaffa et al., arXiv 2026, under review](https://arxiv.org/abs/2610.31119) [F]

**Automatic formulation**
- Systems averaging 79 to 91% on the small sets NL4Opt and NLP4LP average 18% on 223 tasks rebuilt from real MIPLIB models. GPT-5.1 leads with 39%; fine-tuned ORLM, SIRL and OptMATH score 0 to 5.5% — [Constructing Industrial-Scale Optimization Modeling Benchmark, Li, Lu et al., ICML 2026](https://arxiv.org/abs/2602.10450) [F]
- For OR-Tools CP-SAT code the best single-pass score is 75%, or 88% with ten samples and self-checking. When a model must also solve further instances, the top score falls from 78% to 61% — [DCP-Bench-Open, Michailidis, Tsouros, Guns, arXiv 2026; first version ECAI 2025](https://arxiv.org/abs/2506.06052) [F]
- From a written description of only 5 to 10 jobs, LLM-plus-OR-Tools pipelines gave a feasible schedule in 18 to 40% of cases; a team of LLM agents without a solver did about as well — [NL ⇒ Schedule, Liao, Du et al., ACL 2026](https://aclanthology.org/2026.acl-long.1648/) [F]
- OptiMUS-0.3 reports 28.6% on real case studies where fine-tuned models got 0% ([AhmadiTeshnizi, Gao et al., arXiv 2024, revised 2026](https://arxiv.org/abs/2407.19633) [A]). ORLM ([Huang et al., Operations Research 2025](https://arxiv.org/abs/2405.17743) [A]) and LLMOPT ([Jiang et al., arXiv 2024](https://arxiv.org/abs/2410.13213) [A]) report gains on public sets, but an audit found errors in at least 54% of IndustryOR and 26% of NL4Opt items ([A Survey of Optimization Modeling Meets LLMs, Xiao et al., arXiv 2025](https://arxiv.org/abs/2508.10047) [F]).

### Inferences
- Give the LLM a closed set of typed edits (move a date, add a person, close a stand), let code apply them, and show the parsed edit for confirmation: the remaining errors are silent.
- "Why not earlier?" is the weakest question type; answer it from a conflict the solver computed.
- Import projects from structured files, not from prose.

### Gaps
- No paper tests what-if dialogue on several projects sharing people and stands.
- The RCPSP explanation study has no user test.

## 2. Can LLMs plan on their own, or only with verification?

### Takeaway
Not for resource-constrained projects of realistic size. On logic-style planning tasks frontier models have caught up with classical planners, so "LLMs cannot plan" is outdated as a blanket claim. A checker removes wrong plans but does not produce good ones.

### Cited Findings
- PSPLIB projects, thirteen models, no tools: the best (GPT-5.5) gave a feasible schedule for 57% of 30-activity, 23% of 60-activity and 4% of 90- and 120-activity projects. Reordering the same constraints changed results. Single pass, visible reasoning forbidden — [SCHEDBench, Sharma, Sharma, EMNLP 2026 Findings](https://arxiv.org/abs/2608.00991) [F]
- With extended reasoning on, six frontier models averaged 8.3% feasible on 20 project-planning tasks (best 25%), against 77% on job shop — [ConstraintBench, Tso, Schmittou et al., arXiv 2026](https://arxiv.org/abs/2602.22465) [F]
- More optimistic: on RCPSPs with downtimes, windows and conflicts GPT-5 averaged 84.7% feasible (o3 66%, DeepSeek R1 10%), but its weighted score fell from 0.92 on synthetic to 0.66 on data-centre migration cases — [R-ConstraintBench, Jain, Wetter, arXiv 2025](https://arxiv.org/abs/2508.15204) [F]
- Gemini 3.1 Pro solved 245 of 360 newly generated planning tasks against 234 for the best classical planner, at orders of magnitude more energy and time — [Frontier Large Language Models Rival State-of-the-Art Planners, Corrêa, Pereira, Seipp, arXiv 2025, revised 2026](https://arxiv.org/abs/2511.09378) [F]
- PlanBench: o1-preview solved 97.8% of small Blocksworld tasks, 23.6% of those needing 20 to 40 steps, and recognised only 27% of unsolvable ones — [LLMs Still Can't Plan; Can LRMs?, Valmeekam, Stechly, Kambhampati, arXiv 2024](https://arxiv.org/abs/2409.13373) [F]
- TravelPlanner: GPT-4 alone succeeded in 0.6% of cases ([Xie et al., ICML 2024](https://arxiv.org/abs/2402.01622) [A]). LLM-Modulo, where external critics check each proposal ([Kambhampati et al., ICML 2024](https://arxiv.org/abs/2402.01817) [A]), lifted GPT-4o from 8.3% to 23.9% within ten rounds ([Robust Planning with Compound LLM Architectures, Gundawar et al., arXiv 2024](https://arxiv.org/abs/2411.14484) [F]). Translating the request for a formal solver reached 93.9% ([Large Language Models Can Solve Real-World Planning Rigorously with Formal Verification Tools, Hao et al., arXiv 2024](https://arxiv.org/abs/2404.11891) [F]).

### Inferences
- Strongest design: the LLM translates, the solver searches, the checker decides. An LLM proposing schedules to a checker is safe but weak.
- An LLM must never be the source of "impossible" or "optimal".

### Gaps
- I found no test of 2026 models with long reasoning on PSPLIB projects of 60 or more activities.

## 3. What has LLM-driven algorithm discovery achieved for scheduling?

### Takeaway
It yields cheap, readable rules that beat hand-made ones, and programs that scale where an exact solver stalls. It has not been shown to beat CP-SAT on RCPSP.

### Cited Findings
- RCPSP: one search (1,058 candidate rules, USD 10 to 45) gives a priority rule that needs no LLM at run time. On 120-activity projects it is 11.3% above the lower bound, against 12.2% for latest-finish-time and 10.6% for running 36 classic rules and keeping the best. On multi-project sets with over 1,000 activities it beats all 36 together and a genetic algorithm with 5,000 schedules, but not one with 50,000. No exact solver was compared — [Automated Priority Rule Design for the RCPSP, Luo, Vanhoucke, Coelho, arXiv 2026](https://arxiv.org/abs/2609.03754) [F]
- Energy-aware flexible job shop: programs evolved against a formal checker solved 100% of test cases in 1.3 s on average; CP Optimizer solved 61% within 600 s. Cost: at most EUR 20 and 1 to 16 hours per run — [Learning to Solve and Optimize by Evolving Code, Semmelrock, Strizzolo et al., IJCAI 2026](https://www.ijcai.org/proceedings/2026/0451.pdf) [F]
- AlphaEvolve's job-placement rule recovers 0.7% of Google's computing fleet; this is not project scheduling — [AlphaEvolve, Novikov et al., Google DeepMind, arXiv 2025](https://arxiv.org/abs/2506.13131) [F]
- General methods: EoH reports beating hand-made heuristics and FunSearch on three problems ([Liu et al., arXiv 2024](https://arxiv.org/abs/2401.02051) [A]); ReEvo followed ([Ye et al., NeurIPS 2024](https://arxiv.org/abs/2402.01145) [A]).
- Negative result on RCPSP/max: evolved scripts "usually failed to reach a feasible solution", and a CP-SAT variant gave "no advantage over our existing solver" — [Poveda, Teichteil-Königsbuch, SOFT workshop 2026](https://web-genobioinfo.toulouse.inrae.fr/~degivry/soft2026/PovedaTeichteilSoft2026.pdf) [S: search excerpt, the file would not open]

### Inferences
- Use it offline: evolve a starting-plan rule, pass its plan to CP-SAT as a hint, ship plain code. The independent checker can score the candidates.

### Gaps
- Two searches found no paper on LLM-written neighbourhoods inside CP-SAT. The nearest, [Neurosymbolic Large Neighbourhood Search, Delage-Reid, Pesant, Zouaq, CP 2026](https://doi.org/10.4230/LIPIcs.CP.2026.18) [A], treats text and molecules.

## 4. How are agents connected to solvers, and do people over-trust AI-made plans?

### Takeaway
Model Context Protocol (MCP) servers are the usual connector, but evidence for solver servers is limited to small demonstrations. People do accept plausible wrong plans, and refining a plan by chat did not make them better judges.

### Cited Findings
- An MCP server for MiniZinc, SAT and Z3 solved 20 small problems in all five runs each, using 59,000 to 826,000 tokens per problem — [Bridging Language Models and Symbolic Solvers via the Model Context Protocol, Szeider, SAT 2025](https://doi.org/10.4230/LIPIcs.SAT.2025.30) [F]
- Gurobi's MCP server runs locally but "connects to the Intelligence Hub backend" — [Gurobi documentation](https://docs.gurobi.com/projects/intelligence/en/current/mcp-server.html) [F]
- The MCP specification says there "SHOULD always be a human in the loop with the ability to deny tool invocations" — [MCP specification, tools, version 2026-07-28](https://modelcontextprotocol.io/specification/2026-07-28/server/tools) [F]
- Agent2Agent (A2A) reached version 1.0 and claims over 150 supporting organisations, naming no production users — [Linux Foundation, April 2026](https://www.linuxfoundation.org/press/a2a-protocol-surpasses-150-organizations-lands-in-major-cloud-platforms-and-sees-enterprise-production-use-in-first-year) [F]
- The best of 20 models passes 82.2% of 1,000 multi-step MCP tasks; 63.3% of diagnosed failures are reasoning, not tool calls — [MCP-Atlas, Bandi et al., arXiv 2026](https://arxiv.org/abs/2602.00933) [A]
- 248 participants: trust matched plan quality in 3 to 27% of cases for three flawed plans, against 75 to 97% for three sound ones. Letting users edit a sound plan could lower its quality — [Plan-Then-Execute, He, Demartini, Gadiraju, CHI 2025](https://arxiv.org/abs/2502.01390) [F]
- 30 participants: refining LLM plans tended to raise trust without better judgement — [Evaluating Human Trust in LLM-Based Planners, Chen, Yang et al., arXiv 2025](https://arxiv.org/abs/2502.20284) [F]
- The opposite failure: store managers overrode 84% of 99 million AI-made shifts, partly because input data were wrong — [HBS Working Knowledge on Kwon, Moreno, Raman, 2025](https://www.library.hbs.edu/working-knowledge/bad-data-bad-results-when-ai-struggles-to-create-staff-schedules) [S]

### Inferences
- Expose few tools (query, what-if, explain, check), each returning the checker's verdict and proof status, so no agent can present an unchecked plan as valid.
- Show the verdict and input-data quality beside the plan, outside the LLM's text.

### Gaps
- I found no trust study on project or portfolio schedules and no measured benefit of A2A for planning.

## 5. What works with small open-weight models on-premises?

### Takeaway
Models of 8B to 30B become useful when trained for one narrow task or when they fill in a small formal language and a solver does the rest. Free-form scheduling or modelling with them fails.

### Cited Findings
- 300 scheduling tasks, CP-SAT back end, separate verifier: Qwen3.5-27B gave feasible plans in 23.7% directly, 21.7% by writing solver code and 55.3% through a seven-primitive language; the best frontier result was 57%. On single-mode RCPSP it reached only 17%, mostly through lost or garbled precedence links. Models under 20B stayed below 5% — [Improving Natural-Language Combinatorial-Optimization Accuracy in Resource-Constrained Language Models, Sharma, Sharma, MathNLP workshop at EMNLP 2026](https://arxiv.org/abs/2608.18409) [F]
- An 8B model trained on solver feedback repaired 95.3% of infeasible linear models within five steps, against 92.4% for the best commercial model; on mixed-integer models 87% against 71% — [ORLoopBench, ICML 2026](https://arxiv.org/abs/2601.21008) [F]
- OptiMind, 20B, MIT licence, at least 32 GB of GPU memory: 78.5 to 92.3% on three cleaned benchmarks with hints and five solver-feedback turns, close to GPT-5 — [OptiMind, Zhang, Chen et al., Microsoft Research, arXiv 2025, revised 2026](https://arxiv.org/abs/2509.22979) [F], [model card](https://huggingface.co/microsoft/OptiMind-RL)
- gpt-oss-120b gave the best single-pass CP-SAT code (75%); Mistral-Small-24B reached at most 20% — [DCP-Bench-Open](https://arxiv.org/abs/2506.06052) [F]
- gpt-oss-20b is Apache 2.0, supports function calling and runs within 16 GB of memory — [model card](https://huggingface.co/openai/gpt-oss-20b) [F]

### Inferences
- Use a local model only for short edits, questions and wording of solver-computed reasons.
- OptiMind writes Gurobi code, so it does not fit a CP-SAT service directly.

### Gaps
- OptiChat's typed-function results come only from OpenAI models; the smallest, GPT-4o-mini, scored 62.8%. The product needs its own test set.
- None of these papers tests Russian, and I did not search for Russian-language tests separately.
