Feature: Offline ACE training proposes a playbook, never promotes one
  Background:
    Given a copy of the synthetic support-desk ACE project for training

  @ACE-001-A3-01
  Scenario: A candidate that lowers holdout agreement below the baseline is rejected with the metrics
    When the curator's new rule makes the generator worse on the holdout
    And training runs
    Then the run is marked rejected
    And the reasons give the baseline and candidate holdout agreement
    And promote --check refuses the candidate
    And the project's playbook is unchanged

  @ACE-001-A3-02
  Scenario: The curator only changes the playbook through delta operations that cite evidence
    When training runs
    Then every rule that differs from the base playbook was changed by an operation in the trace
    And every changed rule cites training examples from its batch as evidence
    And operations the curator got wrong are dropped with a reason and change nothing
