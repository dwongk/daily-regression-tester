# Baselines

Accepted output per SUT and configuration. A daily run fails when the
generated site differs from the baseline; intentional changes are accepted
by promoting a new baseline through a reviewed PR (Actions → "Promote
baseline"), never automatically.

A baseline is a pinned commit of the configuration's public output
repository (e.g. `dwongk/pbe2027`) — the tester repo stores no copies of
the output. Each daily leg checks the output repository out at the
pinned SHA and derives the baseline snapshots (normalized page text via
the SUT's comparison tooling) and row counts from those files
at run time. Snapshots derived this way are byte-identical to
snapshots seeded from the deployed sites, and row counts match.

Layout per configuration (`baselines/studytools/<config>/`): a single
file, `baseline-meta.json` — the pin: output repository, accepted commit
SHA, page counts, acceptance time. Row counts (e.g. `Mark/people: 411`)
are derived from the pinned checkout at run time, never stored.

Promotion accepts a state of the output repository (typically its
current `main` after SUT output PRs merge). Because the output
repositories are public, this repo never needs to hold snapshot
copies of generated site text.
