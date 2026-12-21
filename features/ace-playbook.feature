Feature: ACE playbooks select only the rules in scope for a case
  Background:
    Given a synthetic support-desk playbook

  @ACE-001-A1-01
  Scenario: An invalid playbook is rejected with the failing path and selects nothing
    When a rule in the playbook has an unknown kind
    Then loading fails naming the JSON path of that rule's kind
    And no rules are selected from it

  @ACE-001-A1-02
  Scenario: A case selects its scope's rules, its ancestors' rules and global rules only
    When the case is a refund request on a paid billing plan
    Then the selected scopes are billing-refunds, billing and global
    And every selected rule belongs to one of those scopes
    And no outage rule is selected

  @ACE-001-A1-03
  Scenario: Retired and candidate rules are never selected
    When the case matches every scope in the playbook
    Then no retired or candidate rule is selected
    And no rule under a candidate scope is selected
