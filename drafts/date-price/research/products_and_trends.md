# AI-assisted project, portfolio and R&D planning: products and AI trends, December 2026

Source types: *doc* (vendor documentation), *mkt* (vendor marketing, blog or press release), *news*, *study*, *survey*, *law*. NF = not found in the public pages read, which does not prove absence. Undated pages were read in December 2026.

## What do leading products offer today?

### Takeaway

The products forecast, compare scenarios or search heuristically; none of the pages read publishes a proof or gap to the optimum, a minimum-cost answer for a target date, or a worst-case guarantee. Access for AI agents through the Model Context Protocol (MCP) is already common.

### Cited Findings

| Product | (a) Optimises under limited resources | (b) Proves optimality or infeasibility | (c) Cheapest way to hit a date | (d) Worst-case guarantee | (e) Tools for AI agents |
|---|---|---|---|---|---|
| Oracle Primavera | Levelling that [delays overallocated work](https://docs.oracle.com/cd/E80480_01/English/user_guides/schedule_management_user_guide/91056.htm) (doc, Nov 2026) | NF | NF | NF; [Monte Carlo chance](https://docs.oracle.com/cd/E80480_01/help/en/user/88293.htm) (doc) | Official: NF; [community server](https://glama.ai/mcp/servers/nizarhamza/p6-mcp) |
| Microsoft Project, Planner | Levelling that [delays or splits tasks](https://support.microsoft.com/en-us/project/distribute-project-work-evenly-level-resource-assignments) (doc) | NF | NF | NF | [MCP](https://techcommunity.microsoft.com/blog/plannerblog/enable-agentic-work-management-with-microsoft-planner-mcp-server/4529339), basic plans, no dependencies (mkt, Jun 2026) |
| Planisware | [Particle swarm](https://planisware.com/resources/ai-ppm/optimize-your-portfolio-one-click-swarm-intelligence), a heuristic (mkt, Feb 2024) | NF | NF | NF | [MCP from 26Q2](https://planisware.com/resources/ai-ppm/unleash-cross-application-ai-agent-collaboration-mcp) (mkt, Jun 2026) |
| Epicflow | [AI search within capacity](https://www.epicflow.com/ai-portfolio-optimiser/) (mkt, Dec 2026) | NF | Partly: ["a price on every date"](https://www.epicflow.com/), three to five ranked moves; no claim of a minimum | NF | NF |
| Smartsheet | NF; [scenario comparison](https://developers.smartsheet.com/ai-mcp/smartsheet/mcp-server-tools) (doc) | NF | NF | NF | [MCP with scenario tools](https://developers.smartsheet.com/ai-mcp/smartsheet/changelog) (doc, Sep 2026) |
| ALICE | [Duration, crews, equipment, idle cost](https://www.alicetechnologies.com/optimization-objectives) (mkt) | Partly: [says when a target is unreachable](https://www.alicetechnologies.com/construction-project-schedule-acceleration-optimization-software); no proof or gap shown (mkt) | Partly: which activities to shorten and by how much; minimum cost NF | NF | NF |
| nPlan | NF; [forecasts learned from 780,000 projects](https://www.nplan.io/) (mkt) | NF | Partly: ranks mitigations by days won back, without a price | NF; probability ranges | [Claude and ChatGPT connector](https://www.nplan.io/blog-posts/schedule-studio-claude-chatgpt-connector) (mkt, 2026) |
| Buildots | NF; [measures site progress](https://www.prnewswire.com/il/news-releases/buildots-enterprise-launches-providing-a-new-ai-ready-data-backbone-for-construction-302953781.html) (mkt, Dec 2026) | NF | NF | NF | NF |
| Spider Project | Levelling, [by its publisher's account](https://en.wikipedia.org/wiki/Spider_Project) (Wikipedia, Nov 2026) | NF | NF | NF | NF |

- Primavera Cloud's AI feature list has one entry, a help assistant that is off by default — [doc, 3 Dec 2026](https://docs.oracle.com/cd/E80480_01/293955.htm). It answers from documentation — [mkt, 18 Nov 2026](https://www.oracle.com/news/announcement/new-oracle-primavera-cloud-ai-capabilities-help-construction-teams-improve-project-planning-and-risk-2026-11-18/).
- The one independent levelling test found is old: in 2009 the best Primavera P6 and MS Project schedules were up to 27% longer than the best known ones on 120-activity test projects — [study](https://open.metu.edu.tr/bitstream/handle/11511/18519/index.pdf).
- ALICE Agent drafts bulk schedule changes and waits for the planner's approval — [mkt, 2 Dec 2026](https://www.constructiondive.com/press-release/20261202-alice-technologies-launches-alice-agent-to-build-refine-and-configure-con-1/).
- AI agents are becoming planned resources. Planview announced agent capacity and token-spend tracking for fall 2026 — [news, 4 May 2026](https://sdtimes.com/agentic-ai/planview-launches-agent-resource-management-redefining-portfolio-resource-management-for-the-ai-era/). Epicflow gives agents capacity, a rate and dates — [mkt, Dec 2026](https://www.epicflow.com/).
- Newer agents coordinate, query and update; no optimiser is described:
  - Coworked's Harmony handles follow-through and administration — [news, 12 May 2026](https://www.thesaasnews.com/news/coworked-raises-1-8m-in-funding).
  - Lumivero's POLI tests scenarios and can run on the customer's own language model — [news, 25 Nov 2026](https://itbrief.com.au/story/lumivero-launches-poli-ai-agents-for-portfolio-planning).
  - OnePlan's MCP server is in preview — [news, 13 Nov 2026](https://techedgeai.com/oneplan-connects-portfolio-management-to-ai-assistants/).
- Onplana says managers should know "the lowest-cost way to meet a specific deadline", then describes a manual cheapest-first procedure — [mkt, 11 Jun 2026](https://onplana.com/blog/budget-vs-schedule-tradeoff).
- Proofs exist one layer down, in solver engines. CP-SAT reports "proven infeasible" and optimal statuses — [doc](https://developers.google.com/optimization/cp/cp_solver). Hexaly publishes a 1.9% average gap on 300-task resource-constrained projects — [mkt, Dec 2026](https://www.hexaly.com/templates/resource-constrained-project-scheduling-problem-rcpsp).

### Inferences

- The open space is a checked answer: a feasible plan with a proven gap, or a proof that the date is impossible plus the minimum price of making it possible. ALICE and Epicflow come closest.
- An MCP server no longer differentiates a product. Tools that return a verdict with evidence could.

### Gaps

- The shared web-search limit ran out before a final sweep of start-ups and solver-based products, so a niche counterexample may exist. The one such search that ran returned only academic papers.
- ALICE's help centre blocked access. A search excerpt mentions an "infeasibility report" — [unread](https://support.alicetechnologies.com/hc/en-us/articles/22918236368535-Constraints-and-Milestones).
- Spider Project's own site did not open. Manuals of Planisware, Epicflow, Planview, OnePlan, Lumivero and Coworked were not read.

## What published evidence is there of effect and of failure?

### Takeaway

Effect figures come from the vendors themselves, and some are samples or projections. Failure surveys are better grounded, but the most quoted failure number is a forecast with no published calculation.

### Cited Findings

- ALICE: Suffolk recovered 42 days on a life-sciences build — [mkt, May 2026](https://ciodive.com/press-release/20260511-alice-introduces-new-optimization-mode-targeted-optimization). Its general claim (17% shorter, 14% less labour cost, 12% less equipment cost) comes without a method — [mkt](https://www.alicetechnologies.com/optimization-objectives).
- Epicflow: KPN's on-time delivery rose from 18% to 80% in under a year. The vendor credits its flow method, not the AI optimiser that builds on it. A defence group's rise from 24% to 77% is what "could" happen — [mkt, Dec 2026](https://www.epicflow.com/ai-portfolio-optimiser/).
- nPlan, own test: the median ratio of forecast to actual duration is 1.14, against 1.63 for log-normal and 2.04 for PERT simulation (1.0 is perfect). It recognised 47.9% of projects delayed by more than 30% — [vendor study, Mar 2026](https://discover.nplan.io/hubfs/nPlan_Performance_Model_1.3.pdf).
- AI in engineering and R&D, 1,500 organisations: 9% report measured enterprise or financial impact; 44% have no evidence or only anecdotes — [survey, Dec 2026](https://www.capgemini.com/insights/research-library/engineering-research-development-pulse-2027/).
- McKinsey, 1,719 respondents: 37% see any effect on operating profit, about the same as in 2025. Agents are scaling at 40% of firms above $1 billion revenue, up from 27% — [news, 25 Aug 2026](https://www.theregister.com/ai-and-ml/2026/08/25/mckinsey-says-enterprise-ai-is-finally-on-the-road-to-roi/5292388).
- Gartner, 298 technology leaders: 35% remain in the pilot phase; 31% find return on investment hard to measure — [news, 14 Dec 2026](https://consumergoods.com/gartner-survey-finds-35-organizations-are-stuck-ai-pilot-phase).
- Gartner predicted in June 2025 that over 40% of agentic AI projects would be cancelled by the end of 2027 — [news](https://www.theregister.com/software/2025/06/29/ai-agents-wrong-70-of-time-carnegie-mellon-study/660959). A reviewer who read the research note found "no survey, no sample and no calculation" — [analysis, 13 Jul 2026](https://airi.com.au/gartner-40-percent-no-shown-math).

### Inferences

- Reproducible results on public benchmarks, with proven gaps, would stand out in this market.

### Gaps

- No independent evaluation of ALICE, nPlan or Epicflow was found.
- The McKinsey and Gartner originals did not open, so news reports are cited.

## Which AI trends of 2025-2026 matter here?

### Takeaway

Language models schedule unreliably but are getting better at translating a problem into a formal model. This favours a design where the model talks, a solver decides, an independent checker confirms, and everything can run on-premises.

### Cited Findings

**Reasoning models and solvers**

- Strong models handle precedence alone but collapse when downtime, time windows and disjunctive constraints interact — [study, Aug 2025](https://arxiv.org/abs/2508.15204).
- SCHEDBench, 1,132 scheduling problems, 13 models: with varied wording the best model is feasible in 55.9% of cases and the average is 15.2% — [study, Aug 2026](https://arxiv.org/abs/2608.00991).
- Translating text into a formal language and calling a solver raised verified feasibility from 23.7% to 55.3% and from 1.3% to 28.3% in the two best set-ups — [study, Aug 2026](https://arxiv.org/abs/2608.18409).
- An agent workflow raised the share of constraint-programming scripts that run correctly as generated from 14.8% to 59.3% — [study, Oct 2026](https://arxiv.org/abs/2610.10184).
- A language model plus constraint reasoning can explain why an optimiser chose one option over another — [study, Oct 2026](https://arxiv.org/abs/2610.31119).

**Formal verification of AI output**

- AWS released Automated Reasoning checks, claiming up to 99% verification accuracy — [mkt, 6 Aug 2025](https://aws.amazon.com/blogs/aws/minimize-ai-hallucinations-and-deliver-up-to-99-verification-accuracy-with-automated-reasoning-checks-now-available/).
- The best agent fully solves 24 of 43 verified-software tasks — [study, 11 Dec 2026](https://arxiv.org/abs/2608.13522).
- "Very few" constraint-programming solvers log machine-checkable proofs — [PhD thesis, 2026](https://theses.gla.ac.uk/86049/).

**MCP adoption**

- The npm package had 410.9 million downloads from 22 November to 21 December 2026 — [registry data](https://api.npmjs.org/downloads/point/2026-11-22:2026-12-21/@modelcontextprotocol/sdk). All MCP development kits passed 5 billion in total — [project blog, 24 Nov 2026](https://blog.modelcontextprotocol.io/posts/mcp-turns-two/).

**On-premises open-weight models**

- Open-weight models trail closed ones by about four months — [study, 29 May 2026](https://epoch.ai/data-insights/open-closed-eci-gap).
- GigaChat 4, November 2026: the 708B model is under an MIT licence — [model card](https://huggingface.co/ai-sage/GigaChat4-708B-A41B). The 37B model is non-commercial — [model card](https://huggingface.co/ai-sage/GigaChat4-37B-A4B).

**Decision intelligence**

- Gartner issued its first Magic Quadrant for decision intelligence platforms in 2026 — [mkt, 5 Feb 2026](https://www.prnewswire.com/news-releases/sas-named-a-leader-in-2026-gartner-magic-quadrant-for-decision-intelligence-platforms-302679823.html).

**Regulation**

- EU: high-risk duties for Annex III uses moved from 2 August 2026 to 2 December 2027, and for Annex I products to 2 August 2028 — [law firm, 27 Jul 2026](https://www.lewissilkin.com/insights/2026/07/27/the-digital-omnibus-on-ai-enters-into-force-today). Annex III includes "safety components in the management and operation of critical digital infrastructure" — [law](https://artificialintelligenceact.eu/annex/3/).
- Russia, law 243-ФЗ, in force from 1 September 2026, covers fundamental models with at least 1 billion parameters. From 1 March 2027 the Government sets the cases where only sovereign or national models are allowed. Systems built or in use by then are exempt until 1 September 2032 if data stay in Russia — [law](http://www.kremlin.ru/acts/bank/53467/print).
- The "trusted models" concept was removed from that bill — [law firm, 13 Jul 2026](https://denuo.legal/ru/insights/news/I30/).
- Significant critical-infrastructure (КИИ) objects must move to Russian software: categories 1-2 by 1 September 2028 where registered software exists (extensions possible), category 3 by 1 January 2036 — [news, 18 Nov 2026](https://www.interfax.ru/russia/1129931).
- ФСТЭК order № 117, in force from 1 March 2026, requires trusted AI technologies and detection of unreliable answers. The review contradicts itself on whether significant КИИ objects are covered — [analysis, 13 Oct 2026](https://habr.com/ru/companies/ussc/articles/1088988/).
- ПНСТ 1046-2026, a preliminary standard on AI in КИИ, runs from 1 April 2026 to 1 April 2029 — [standards committee](http://tc164.ru/tpost/3rukbczdj1-obzor-novih-utverzhdennih-natsionalnih-s).

### Inferences

- A solver core appears to fall outside 243-ФЗ, so the language model should be optional, replaceable and local. An R&D planner is not obviously an Annex III "safety component". Both readings need a lawyer.
- Proof logging plus a small independent checker would be rare among both planning products and solvers.

### Gaps

- The texts of order № 117, the КИИ decree and ПНСТ 1046-2026 were not read.
- Download counts include automated builds, so they do not show the number of users.

## What do executives and planners say they lack?

### Takeaway

They lack a view of capacity, data they trust, and recommendations they can defend. Only 10-14% would act on AI advice without review.

### Cited Findings

- Capital-project professionals: 81% name fragmented data as the top challenge; 85% call explainability very or critically important; 10% would act on AI advice without significant review — [vendor survey, Jun-Aug 2026](https://lumivero.com/resources/research-reports/the-state-of-ai-in-capital-project-decision-making/).
- 401 senior executives: 44% have an effective portfolio process; 19% have all the data they need; 59% reprioritise more than half of their projects because of poor resource forecasting; 14% would trust AI without human review — [news on a Broadcom survey, 4 Mar 2026](https://techstrong.it/featured/survey-it-leaders-hope-ai-will-narrow-strategic-portfolio-management-gap/).
- 667 planning leaders: capacity planning is the biggest execution challenge, and nearly one project in three fails to deliver value — [news on a Tempo survey, 11 May 2026](https://www.globalprojectleader.co.uk/2026/05/new-research-reveals-strategic-portfolio-management-is-becoming-a-competitive-advantage/).
- Resource managers: 47% lack visibility of capacity and demand; 9% wholly trust their data; 71% forecast up to three months ahead; 17% actively use AI — [vendor survey, 2026](https://www.runn.io/reports/state-of-resource-management-2026).
- Engineering and R&D executives: 82% say speed to market needs major improvement; 75% fear losing market share if they innovate too slowly, against 44% a year earlier — [survey, Dec 2026](https://www.capgemini.com/insights/research-library/engineering-research-development-pulse-2027/).
- 143 R&D executives: nearly seven in ten cite duplicated effort and poor portfolio harmonisation; as many cite too many parallel projects and reluctance to stop them — [mkt, 5 Jan 2026, original survey not named](https://www.itonics-innovation.com/blog/optimizing-rd-resources).

### Inferences

- The need is a decision that can be defended: price, reason, evidence and a named approver. A chat window alone does not meet it.
- Because input data are weak, a service should show which input would change the verdict.

### Gaps

- Every survey here is sponsored by a vendor or consultancy. Lumivero gives no sample size on the page read.
- No survey found asks R&D planners about proofs, guarantees or the price of a date.
- The PMI and GAO pages blocked access, so their figures are left out.
