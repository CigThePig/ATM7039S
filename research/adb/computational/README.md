# Computational research for ATM7039S

Use this workflow when an offline result can change what we build, what we ask the owner to test, or how we interpret a test. Start with the project's [validation workflow](../../../docs/research-validation-workflow.md) and existing observations.

1. **Write down the question and the next decision.** For example, can the packaged program wait for the first input event? A passing test lets us prepare a handheld trial. A failure tells us which boundary to fix. Stop when the remaining alternatives lead to the same decision.
2. **Derive the expected result independently.** Pin the release, binary or physical record and extract only the relevant facts. Keep the expected values sourced separately from the code or DT being tested. Record when multiple sources share lineage. A candidate and its own test table can agree on the same mistake.
3. **Name the substituted interfaces.** A callback fixture may execute linked ARM instructions against synthetic registers. A userspace fixture may stub a syscall. A firmware trace may stop before either interface is exercised. Write down what runs for real at each layer.
4. **Cross the cheapest missing boundary.** Start with source, resolved config and linked symbols if they settle the question. Use one combined check when it takes a real interface to discriminate. Compare events and final state, and try one plausible wrong case to check that the observer would catch it.
5. **Keep the first difference and the limits.** Record revisions, inputs, command, result, and the boundary reached. Label synthetic, emulated, source-derived and physical results. An unchanged final state can hide a missing press or release. Keep unknowns explicit and choose a physical observation only when it can resolve a question under the existing plan.

## Predictive check before a physical trial

The December 6 trials showed that steps 2–5 can pass while the selected branch of a recognized unknown is wrong. Before asking for a trial, also do the following. [Retrospective](retrospective.md)

6. **Turn each recognized unknown into executable hypotheses.** Use [`predictive.py`](predictive.py). Generate the alternatives from pre-test evidence (for example, every layout the original table supports, or every plausible data-path transform, swept over its parameter range rather than one representative value) and mark each `pre-test`.
7. **Run three models under every hypothesis:** the candidate, the original firmware or driver where it exists, and the existing fixture. A hypothesis where the candidate fails, the original survives and the fixture is blind is a pre-trial risk. Resolve it, cover it, or name it in the trial plan.
8. **Diff the candidate against the original instruction trace.** Use a complete write capture of the replay; absence from selected snapshots does not show a register is never written. Flag registers the original never writes, values it never uses, and register names that disagree between source lineages ([`tf1_datapath.py`](tf1_datapath.py) is the template).
9. **Attack the oracle and the model.** Feed degenerate data to every check before the final one. Mutate the reference model, and add a scenario for any mutant that survives.
10. **Make the trial diagnostic.** Prefer self-describing data and capture enough of the raw result to evaluate every open hypothesis. Use the engine's cost-ranked discriminators to pick the cheapest observation that separates them.

## After an unexpected physical result

Keep the failing package unchanged as a control. Add the observation to the case and rerun it. Record which pre-test hypotheses survive and label explanations written afterwards as `post-observation`. Run the cheapest discriminator, which is often an already-taken photograph or log. Keep the matching scenario as a regression for the next candidate. Generalize the blind spot into steps 6–10 only when it changes a check.

Use a proof when a specific invariant is worth quantifying over every input and its scope is clear. A proof about word operations complements a check of the linked driver and a test of the actual interface. Keep the statement independent of the proof and include a counterexample to an incomplete statement. Lean is optional. The existing ADB measurements and qualification rules govern all live research. [Measurement registry](../measurements.md) · [Qualification plan](../measurement-qualification-plan.md)

## First worked example

[The D-pad demonstration](dpad.md) shows how an independent Koriki mapping and one real ARM input wait exposed a blocker. [PR #12](https://github.com/CigThePig/ATM7039S/pull/12) carries the implementation and the owner trial.

[The graphical follow-on](dpad-graphical.md) checks the exact packaged renderer through real evdev and framebuffer pixels, including overlap and a partial release.

[The SD2 FIFO study](sd2-cpu-fifo.md) compares a documented AHB option with original U-Boot DMA writes and uses a negative control to expose the emulator’s transport limit.

For future cases, record the question, expected result and source, substituted layers, smallest discriminating check, first difference, and the decision and remaining unknowns. Reuse the existing replay and evidence ledgers when appropriate. For example, a shutdown trace can compare alternative explanations up to the first observable divergence before asking the owner for another power cycle.

[Full controller mapping](gamepad.md) extends the release witness to all 22 rows and defines the independent expectations for the OpenOyster candidate.

[December 6 retrospective](retrospective.md) executes the original Koriki poll against both wirings ([`gamepad_layouts.py`](gamepad_layouts.py)). It also audits the TF1 fixture and the data path ([`tf1_datapath.py`](tf1_datapath.py)), and introduces the predictive steps above.
