Feature: Configurable sub points per period
  A coach can choose how many slots each quarter/half is split into (1–4).
  The keeper only changes at period breaks, the coach's sub limit applies at
  every mid-period sub point, and playing time stays fair.

  Scenario Outline: Plan honours the chosen slots per period
    Given a <size>v<size> match of <periods> periods split into <spp> slots each
    And a squad of <players> players <keeper>
    When the rotation is generated
    Then the plan has <total> slots
    And the keeper only changes at period breaks
    And every player's playing time is within 1 slot of the rest of the outfield squad

    Examples:
      | size | periods | spp | players | keeper                   | total |
      | 5    | 4       | 1   | 8       | with a specialist keeper | 4     |
      | 5    | 4       | 3   | 8       | with a specialist keeper | 12    |
      | 5    | 4       | 4   | 9       | with no specialist       | 16    |
      | 7    | 4       | 1   | 10      | with no specialist       | 4     |
      | 7    | 4       | 3   | 10      | with a specialist keeper | 12    |
      | 7    | 4       | 4   | 11      | with no specialist       | 16    |
      | 9    | 2       | 1   | 12      | with no specialist       | 2     |
      | 9    | 2       | 3   | 12      | with a specialist keeper | 6     |
      | 9    | 2       | 4   | 13      | with no specialist       | 8     |

  Scenario Outline: The coach's sub limit applies at every mid-period sub point
    Given a 7v7 match of 4 periods split into <spp> slots each with a sub limit of <cap>
    And a squad of 9 players with no specialist
    When the rotation is generated
    Then no mid-period sub point changes more than <cap> players

    Examples:
      | spp | cap |
      | 3   | 2   |
      | 4   | 2   |
      | 3   | 3   |
