"""Task-independent instructions available to the automated retry scheduler."""

SEARCH_STRATEGIES = (
    (
        "model-screening",
        "Design a compact Python search. Derive a cheap specification or validity predicate "
        "from the statement and separately model the relevant behavior of the submission. "
        "Choose legal inputs and screen many of them in Python within the generator CPU limit. "
        "Use the actual agrees(data) on promising candidates. A disagreement between your "
        "models is just a lead. Print the complete legal input when the real checker disagrees.",
    ),
    (
        "valid-constructions",
        "Derive a construction from the statement that produces legal inputs by design. "
        "Identify which independent dimensions, if any, matter for this submission. Choose "
        "their values and vary them independently and together. Verify that the emitted "
        "inputs actually have your intended properties. Use agrees(data) to select a "
        "counterexample. Keep construction and serialization within the generator limits.",
    ),
    (
        "contrast-search",
        "Choose two legal inputs whose required behaviors you can derive independently "
        "from the statement, and identify a change between them that is relevant to the "
        "submitted algorithm. Build a compact generator that explores such related inputs "
        "and uses the real checker on selected candidates. For tasks with several correct "
        "answers, use agrees(data) to check validity and optimality.",
    ),
)
