Feature: The offline ACE evaluation run is reproducible, verified and leak-free
  Background:
    Given a copy of the synthetic support-desk ACE project

  @ACE-001-A2-01
  Scenario: A hermetic run on fake: reproduces the same ledger byte for byte
    When the evaluation runs twice with the same seed, run id and clock
    Then both run directories hold identical bytes
    And run.json lists the sha256 of every other file in the run

  @ACE-001-A2-02
  Scenario: An example whose source hash differs from its record is excluded and listed
    When one ticket file is edited after it was recorded
    And the evaluation runs
    Then that example is listed as excluded for a sha256 mismatch
    And it appears nowhere in the trace

  @ACE-001-A2-03
  Scenario: Holdout examples are never shown to the evaluator
    When the evaluation runs with an evaluator that records what it is shown
    Then the evaluator saw only train examples
    And every holdout example was scored by the generator
