Feature: A fixed test set, chosen by a human, scores every playbook on the same examples
  A random holdout changes with the data and the seed. To compare playbooks, or a
  playbook before and after a model change, a project names its test examples in
  advance. They are the whole holdout: never trained on, and the only examples an
  evaluation with a test set runs.

  Background:
    Given a copy of the synthetic support-desk ACE project for a test set
    And a test set of t02, t05, t08 and t11

  @ACE-001-A6-01
  Scenario: Training never sees the test set, and two playbooks are scored on it alike
    When training runs with the test set
    Then no test-set example reached the evaluator or the curator
    And the promotion check was scored on exactly the test set
    When the project's playbook and the run's candidate are each evaluated on the test set
    Then both evaluations ran only the test-set examples
    And each records the same test-set hash and a table of human against generator answers
    When the test set names an example the dataset excluded
    Then the evaluation refuses before any model call, naming that example and why
