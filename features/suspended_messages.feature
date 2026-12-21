Feature: Suspended messages

  # Donations

  Scenario: Donation goes into the pool
    Given the pool has 100 units
    When a user donates 200 units
    Then the pool has 300 units

  Scenario Outline: Invalid donation
    A donation must be a whole number of at least 1.

    Given the pool has 100 units
    When a user donates <amount> units
    Then the donation is rejected with "The donation must be a whole number of at least 1"
    And the pool has 100 units

    Examples:
      | amount |
      | 0      |
      | -5     |
      | 0.5    |
      | 12.5   |

  # Quota

  Scenario Outline: Daily message quota formula
    Daily quota = ((pool / users) / 30 )* 5, rounded down.

    Given the pool has <pool> units
    And there are <users> users
    When the daily quota is calculated
    Then each user can send <quota> messages today

    Examples:
      | pool | users | quota |
      | 300  | 2     | 25    |
      | 100  | 3     | 5     |
      | 0    | 2     | 0     |

  Scenario: Messages sent today are subtracted
    Messages left = daily quota - messages sent today. Never below 0.

    Given each user can send 25 messages today
    And user A sent 10 messages today
    Then user A has 15 messages left today

  Scenario: Donation recalculates the quota
    A donation recalculates the quota right away.

    Given the pool has 300 units
    And there are 2 users
    When a user donates 300 units
    Then each user can send 50 messages today

  Scenario: New user recalculates the quota
    A new user recalculates the quota right away.

    Given the pool has 300 units
    And there are 2 users
    When a new user registers
    Then each user can send 16 messages today

  # Sending messages

  Scenario: User has quota
    Given the pool has 300 units
    And a user has 1 message left today
    When the user sends a message
    Then the reply is "Your message is received"
    And the user has 0 messages left today
    And the pool has 299.8 units

  Scenario: User has no quota
    Given the pool has 300 units
    And a user has 0 messages left today
    When the user sends a message
    Then the reply is "You hit your limit"
    And the pool has 300 units

  # Same time

  Scenario: Two users send a message at the same time
    Given the pool has 300 units
    And user A has 5 messages left today
    And user B has 5 messages left today
    When user A and user B send a message at the same time
    Then both get "Your message is received"
    And the pool has 299.6 units

  Scenario: One user sends two messages at the same time with 1 left
    Given the pool has 300 units
    And user A has 1 message left today
    When user A sends two messages at the same time
    Then one gets "Your message is received"
    And the other gets "You hit your limit"
    And the pool has 299.8 units

  # New day

  Scenario: New day starts at 00:00 UTC
    Given the pool has 300 units
    And there are 2 users
    And user A sent 25 messages today
    And the time is 23:59 UTC
    When the time becomes 00:00 UTC
    Then the daily quota is calculated again
    And user A can send messages again

  Scenario: Quota uses the remaining pool the next day
    Given the pool has 290 units
    And there are 2 users
    When a new day starts
    Then each user can send 24 messages today

  Scenario: Unused messages are not taken from the pool
    Given the pool has 300 units
    And there are 2 users
    And no user sent a message today
    When a new day starts
    Then the pool has 300 units
    And each user can send 25 messages today

  # New user

  Scenario: New user lowers the quota
    Given the pool has 298 units
    And there are 2 users
    And user A sent 10 messages today
    When a new user registers
    Then each user can send 16 messages today
    And user A has 6 messages left today

  Scenario: User is already over the new quota
    Given the pool has 296 units
    And there are 2 users
    And user A sent 20 messages today
    When a new user registers
    Then each user can send 16 messages today
    And user A has 0 messages left today
    And user A gets "You hit your limit" on the next message
