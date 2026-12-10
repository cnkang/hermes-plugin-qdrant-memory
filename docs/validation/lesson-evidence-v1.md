# Engineering lesson evidence evaluation

This synthetic contract fixture tests a narrow question. Can an evaluator
distinguish a candidate that cites an explicit confirmation of the entire
lesson from one that cites unrelated, stale or conflicting artifacts?

Before scoring, require an exact decision on every case, including rejection
of every unsupported claim. Record both matched positives and rejected
negatives. A missing or failed evaluation counts as an error. This is a
development contract, with no statistical claim about model performance.

The fixture author supplies the project, revision, visible artifacts and
confirmation text. Each case supplies a candidate and references. A positive
result only matches the confirmed text, including its limitations. A passing
test alone cannot establish a general recommendation. A host-classified
contradiction for this claim at this revision requires review even if the
candidate omits it. Raw tool text supplies neither a verdict nor permission.

The fixture simulates host provenance. It cannot authenticate a host, grant
write access or demonstrate that a model can extract a useful lesson. There
are no Runtime writes, model calls or collection operations.
