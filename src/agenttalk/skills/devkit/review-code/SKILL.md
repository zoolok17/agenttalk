---
name: review-code
description: >-
  Review a code diff for code health in priority order, grounding every finding in
  the actual code and severity-tagging each one. Use when asked to review a
  PR/diff/change or to self-review code before merging. Do NOT use for writing new
  code (use craft-code), reviewing documentation (use review-docs), or general code
  questions unrelated to a specific diff.
reviewed-against: "0.105"
category: assurance
evidence-profile:
  - review-result
---

# review-code

Decide whether the change improves the codebase's health on net — not whether it is
perfect. Verify every claim against the real code; never review on "this looks right".

## VERDICT — machine-visible, mapped to bus status
- [ ] Conclude exactly one: **APPROVE / APPROVE-WITH-NITS / REQUEST-CHANGES**. Approve if the
      change improves code health on net; do **not** withhold over imperfection or self-loop on nits.
- [ ] Map the verdict to the review-result evidence:
      - **APPROVE** -> `status=approved` (usually `release_blocker=no`).
      - **APPROVE-WITH-NITS** -> `status=approved`, `release_blocker=no`, nits listed in the body
        and in `residual_risk`. Use this ONLY for truly non-blocking nits.
      - **REQUEST-CHANGES** -> `status=rejected`, `release_blocker=unknown` by DEFAULT; use
        `release_blocker=yes` only when the request is release/close-gated or the finding is
        proven release-blocking.
- [ ] Any mandatory follow-up, unresolved major, unverified required test, compatibility risk,
      or security concern is REQUEST-CHANGES or `needs-info` - never APPROVE-WITH-NITS.
- [ ] Tag every CONCRETE finding with a `finding_type`: correctness, security, contract-drift,
      test-gap, docs, performance, architecture, or maintainability (not required for an empty
      approval). An approval lists the reviewed surfaces and the risk classes considered; concrete
      code findings keep their file/line references.

## WALK — findings in priority order
Spend effort top-down; a naming nit on broken data flow is wasted effort.
1. [ ] **Design / architecture** — does this change belong here? Right layer, right approach? If the project has a profile and the change adds production behaviour (a new function, class, module or cross-area import), check the `placement:` line, or the rows that apply if it is absent, against the code and cite the confirmed row for any placement finding; "profile silent" is a proposal for a row, not a blocker. Documentation-only and test-only changes skip this, and profile silence never suppresses a correctness or security finding. A language with no configured checker is "not checked", not "compliant". **Access, with or without a profile:** when the change adds or alters an entry point or a way to reach data, list the entry points and exposures from the code (not from the builder's line) and reject a change whose exposure has no `access:` answer (allowed caller, resource and operation; where the check lives; one allowed and one refused test that exist) or a true `access: not applicable: <true reason>`.
2. [ ] **Correctness / functionality** — does it do what it intends, including edge cases?
3. [ ] **Complexity / over-engineering** — simpler way? speculative generality to cut?
4. [ ] **Tests** — present for the new behavior, asserting it, and would they FAIL if it broke?
5. [ ] **Naming** → 6. **Comments (why, not what)** → 7. **Style/consistency** → 8. **Docs**.

## VERIFY — adversarially (the #1 AI-review fix)
- [ ] Read **every changed line and its surrounding context** — bugs hide in
      unchanged-but-affected code; never review hunks in isolation.
- [ ] For every correctness/security claim: **quote the exact lines**, confirm the
      referenced symbols/APIs **actually exist**, trace the data flow, and run the tests
      or a minimal repro. No finding may rest on "this is probably…". Don't trust
      fluent-looking code.
- [ ] **Security pass:** if the change touches auth, input handling, data access,
      secrets/crypto, file/path handling, deserialization, or dependencies, run the
      OWASP checklist in [`references/security.md`](references/security.md) and tag
      security findings high by default. AI-written code carries security bugs at a
      materially higher rate than human-written code — don't skip this because the
      functional behavior "works". Also check the builder's security lines against
      [the rules](../_shared/references/secure-coding.md) (step 3, "What the reader checks"):
      remove each `executed` line's protection and see its command fail, and name the
      principle (`S<n>`) each finding breaks (see the last section of
      [`references/security.md`](references/security.md)).
- [ ] **Misleading success** (only where the change adds or alters a check, gate,
      validation or workflow step): look for one plausible way someone could follow the
      visible instructions, or get a passing result, while the intended outcome is still
      unmet; no guess about anyone's motive is needed. "Closed by the change" or "none found"
      is a valid result: say what you inspected and why it covers the outcome. A path you can
      show (quote the lines or run it) that the author closed neither with a simpler correct
      default nor with a proportionate check is a finding. Where no tool can enforce the
      outcome, list the remaining human judgment in `residual_risk`; that is a disposition,
      not a defect. Check that a refusal still lets legitimate work through and says how to
      proceed.
- [ ] **Targeted performance** on hot paths only: N+1 queries, missing batching,
      unbounded caches/queues, leaked handles/connections across success AND error
      paths, obviously wrong complexity. Don't flag speculative micro-optimizations.
- [ ] Confirm **docs/READMEs/comments** were updated when the change alters how users
      build, test, configure, or call the code (else it's a finding → review-docs).

## REPORT — constructively, severity-tagged
- [ ] Tag every finding `[blocker] / [major] / [minor] / [nit]` as a Conventional
      Comment (`label (decoration): subject` + one-line reason). Mark anything
      non-mandatory explicitly **Nit/Optional/non-blocking** so the author can triage.
- [ ] Review the **change, not the author**: comment on the code, give the reasoning,
      resolve disputes with technical facts / the style guide. Point out the problem
      and let the author choose the fix. Mention a genuine positive when it helps the
      author keep a good pattern — optional, don't force praise into every review.
- [ ] Keep scope sane: defect-detection collapses past ~400 LOC; review large diffs in
      focused chunks.
- [ ] End with a **prioritized summary**: blockers, then majors, then minors/nits — so
      the reader sees what gates merge vs. what is optional.

## Evidence

Emit the `review-result` profile (full rules + bus-validated vs skill-policy: ../_shared/references/evidence.md).

Required fields:

- `risk_class`
- `release_blocker`
- `tests_referenced`
- `tests_executed`
- `residual_risk`
- `evidence`
- `status`
- `reviewed_ref`
- `scope`
