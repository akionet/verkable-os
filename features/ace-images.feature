Feature: Pictures the human judged reach the model, verified like every other source
  A workflow whose humans judge pictures (photos, screenshots) can hand them to
  the ACE harness. Each image is hashed like a source file, attached to agents
  that declare `images: true`, and recorded in the ledger by hash only.

  Background:
    Given a copy of the support-desk ACE project with a screenshot per ticket

  @ACE-001-A5-01
  Scenario: An example with an image reaches the generator with that image
    When the evaluation runs
    Then the generator answered t02 from its screenshot
    And the ledger records each example's image hash and no image path
    When one screenshot is edited after it was recorded
    And the evaluation runs
    Then that example is listed as excluded for an image sha256 mismatch
