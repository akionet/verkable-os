Feature: ACE workflow projects are data the engine is handed, never something it knows
  The reference ACE project is one directory under workflows/. Deleting it, or any
  other project, must leave every engine test green. CI also proves this by deleting
  every workflow project and running the whole suite (the "workflows removable" job).

  @ACE-001-A4-01
  Scenario: Deleting the reference workflow directory leaves every engine test green
    Given a copy of the repository's workflows directory
    When every workflow project is deleted from the copy
    Then no ACE project is discovered and the project check has nothing to run
    And no engine, test or CI file names any workflow project
    And the ACE engine tests read only their own fixtures
