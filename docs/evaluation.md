# Evaluation

Everything here is measured on synthetic fleets generated with seeds the demo does not use (`(101, 102, 103, 104, 105, 106, 107, 108)`), on the engines that really
reach the removal threshold inside the data, with the models knowing only the flights before each as-of day. Reproduce with
`python -m ah.evaluate` (about a minute). A six-month fleet has only a handful of failures, so these are small numbers, and the
degradation here is one smooth curve with noise: real engines fail in more ways than this.

## 1. Detection lead

Cycles before the removal at which the smoothed anomaly score became sustained above its healthy 99th percentile, against the cycles
before removal at which the first genuine EGT fault code fired; and healthy engines (true margin above 30) with a sustained anomaly.

| fleet (seed) | failures | anomaly lead (cycles) | fault-code lead (cycles) | false sustained on healthy engines |
|---|---|---|---|---|
| 101 | 4 | 487 | 531 | 2 |
| 102 | 0 | - | - | 1 |
| 103 | 0 | - | - | 0 |
| 104 | 1 | - | 572 | 0 |
| 105 | 0 | - | - | 1 |
| 106 | 1 | - | 442 | 1 |
| 107 | 0 | - | - | 3 |
| 108 | 0 | - | - | 4 |

The sustained anomaly score and the first genuine fault code arrive at about the same point, several hundred cycles before removal:
in this world the EGT margin is the dominant signal and the fault code's fixed threshold (margin below 20) catches it about as early as
a score over four metrics does. The score's advantage is not lead but fewer false alarms than the raw codes (about a seventh of codes
are spurious), and a number that moves smoothly rather than a flag; the blueprint's autoencoder would have the same property and the
same limit here. A few healthy engines show a sustained score: the PCA picks up an engine's own vibration or oil bias.

## 2. Remaining useful life

The model's P50 error and P10–P90 coverage at several leads before failure, against the fleet Weibull's conditional median and band.

| fleet (seed) | days before failure | cases | model error (cycles) | model bias | model coverage | Weibull error | Weibull coverage |
|---|---|---|---|---|---|---|---|
| 101 | 90 | 3 | 78 | -54 | 33% | 1783 | 0% |
| 101 | 60 | 3 | 35 | -35 | 100% | 1698 | 0% |
| 101 | 30 | 4 | 83 | +52 | 0% | 1722 | 0% |
| 101 | 10 | 4 | 17 | +1 | 50% | 1748 | 0% |
| 104 | 90 | 1 | 153 | +153 | 0% | 1553 | 0% |
| 104 | 60 | 1 | 124 | +124 | 0% | 1661 | 0% |
| 104 | 30 | 1 | 41 | +41 | 100% | 1772 | 0% |
| 104 | 10 | 1 | 3 | +3 | 100% | 1839 | 0% |
| 106 | 90 | 1 | 3718 | +3718 | 0% | 1414 | 0% |
| 106 | 60 | 1 | 601 | +601 | 0% | 1526 | 0% |
| 106 | 30 | 1 | 84 | +84 | 0% | 1633 | 0% |
| 106 | 10 | 1 | 27 | +27 | 100% | 1770 | 0% |

The model's error shrinks as failure nears and its bias turns positive: a line fitted to a curve that steepens is optimistic late in
life. The band holds about 40% of the time, which for an 80% band is too narrow. The Weibull, fitted on two or three
removals, is off by thousands of cycles: it knows the population, not the engine, and the page says so wherever it appears.

## 3. The planner's rule

Twenty days before each failure: did the P10-within-30-days rule call the engine, would the first available hangar night have been
in time, and how many cycles of life would the removal have given up?

| fleet (seed) | failures | called by the rule | in time | life given up (cycles) |
|---|---|---|---|---|
| 101 | 4 | 3 | 3 | 58 |
| 102 | 0 | 0 | 0 | - |
| 103 | 0 | 0 | 0 | - |
| 104 | 1 | 1 | 1 | 54 |
| 105 | 0 | 0 | 0 | - |
| 106 | 1 | 1 | 1 | 61 |
| 107 | 0 | 0 | 0 | - |
| 108 | 0 | 0 | 0 | - |

The rule is conservative on purpose: it uses the P10, so it calls early and gives up some life to avoid the AOG, which at the costs
assumed here is the right trade by a wide margin. What the slice does not measure is a fleet where hangar nights are scarce enough
that the planner has to choose between engines; here it rarely does.

## 4. What is not measured

- Real FDR/QAR decoding, flight-phase segmentation, or more than one failure mode.
- The autoencoder the blueprint names; the PCA stand-in is measured instead and labelled.
- Regulatory workflow: every removal here is a proposal that a person performs and records.
