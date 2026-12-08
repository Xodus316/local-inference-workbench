# SPEC.md

## 1. Goal
Create a polished, playable classic Snake game in a browser window using vanilla web technologies. The application must be self-contained, highly accessible, and follow a strict public DOM contract to allow for automated browser testing. The game will feature a 20x20 grid, score tracking (including persistent best scores), and responsive controls.

## 2. Stack and Constraints
- **Languages**: HTML5, CSS3, JavaScript (ES6+).
- **Libraries**: None. No frameworks (React, Vue, etc.), no build tools (Webpack, Vite, etc.), and no external CDNs or assets.
- **Backend**: None. No server-side logic or databases.
- **Dependencies**: No runtime dependencies or package managers (npm/yarn) are required for the application to run.
- **Constraints**:
  - Must use static `web/index.html`.
  - Game loop timing must be driven by Playwright-interceptable timers (`setInterval` or `setTimeout`) at 150ms intervals.
  - **Do not use `requestAnimationFrame`** or other non-interceptable clocks to advance game state.
  - No network dependencies or uncaught browser errors.

## 3. Files
- `web/index.html`: The static entry point containing the game structure and UI.
- `web/style.css`: Styles for the game board, snake segments, food, and UI elements.
- `web/game.js`: The complete game engine, including input handling, collision detection, and DOM synchronization.
- `README.md`: Documentation including instructions for running a local static server.
- `tests/dev/test_smoke.py`: A suite of smoke tests to verify basic application integrity.
- `tests/acceptance/test_snake.py`: Comprehensive Playwright-based acceptance tests verifying the public contract.

## 4. Public Interface
The application is interacted with via the browser DOM. Tests will rely exclusively on the following:

### DOM Elements & Accessibility
- **Game Board**: An element with ID `#board`, `role="grid"`, and an accessible name of "Snake board".
- **Grid Cells**: Exactly 400 elements with `role="gridcell"` inside `#board`. Each cell must have:
  - `data-x`: Integer (0-19).
  - `data-y`: Integer (0-19).
  - `data-kind`: One of `empty`, `head`, `body`, or `food`.
- **Status Display**: An element with ID `#status`, `role="status"`, displaying the current game state (e.g., "Ready", "Running", "Paused", "Game over").
- **Score Display**: An element with ID `#score`, accessible name "Score", displaying the current score as an integer.
- **Best Score Display**: An element with ID `#best-score`, accessible name "Best score", displaying the high score.
- **Controls**:
  - A button named "Start" (exact match).
  - A button named "Pause" or "Resume".
  - A button named "Restart".

### User Inputs
- **Keyboard**: Arrow keys and case-insensitive `WASD` for steering. `P` or `Space` for pause/resume.
- **Mouse/Touch**: Clicking the Start, Pause, and Restart buttons.

## 5. Acceptance Criteria

### Visuals & Structure
- **AC-1**: The document title contains "Snake". The game displays a clearly titled interface and a 20x20 grid.
- **AC-2**: The board is visually responsive, fitting within a 375px-wide viewport without horizontal overflow.
- **AC-3**: Head, body, food, and empty cells are visually distinguishable by different colors.
- **AC-4**: The board is focusable via keyboard.

### Initial State
- **AC-5**: On first load, status is "Ready", score is 0, and the snake consists of three segments: head at (10,10), body at (9,10), and body at (8,10), facing right.
- **AC-6**: Exactly one food item is spawned in an unoccupied cell on load.

### Gameplay & Movement
- **AC-7**: Movement occurs exactly once every 150ms.
- **AC-8**: The game loop is driven by `setInterval` or `setTimeout` to ensure compatibility with Playwright's fake clock.
- **AC-9**: Steering follows strict input rules:
    - A single `pendingDirection` is maintained, initialized to the current direction.
    - A `hasTurnedThisTick` flag tracks if a turn has been accepted during the current interval.
    - On key press for `newDirection`:
        - If `newDirection` is the opposite of `pendingDirection`, it is ignored.
        - If `newDirection` is perpendicular to `pendingDirection` AND `hasTurnedThisTick` is `false`, `pendingDirection` is updated to `newDirection` and `hasTurnedThisTick` is set to `true`.
        - Otherwise, the input is ignored.
    - On each tick, the snake moves in the `pendingDirection`, and `hasTurnedThisTick` is reset.
- **AC-10**: Eating food increases snake length by one, adds 10 points, and spawns a new food item in an unoccupied cell.
- **AC-11**: Hitting a wall or a non-vacating body cell results in "Game over" status and stops movement.
- **AC-12**: Moving into the cell currently occupied by the tail is permitted if that tail cell is vacated during the same tick (i.e., the snake is not growing).

### Controls & State Management
- **AC-13**: The "Start" button begins play. "Pause" freezes movement and score; "Resume" continues it.
- **AC-14**: The "Restart" button resets the game to the initial state (score 0, initial snake, one food) while preserving the best score. It works during play, pause, or game over.
- **AC-15**: "Start" is disabled during active/paused play. "Pause" is disabled when the game is not running or is already paused.
- **AC-16**: `P` or `Space` toggles pause/resume.

### Persistence & Accessibility
- **AC-17**: The best score is persisted in `localStorage` and survives page reloads. The application must handle `localStorage` unavailability gracefully.
- **AC-18**: Keyboard instructions are clearly visible.
- **AC-19**: Page scrolling is prevented when using game controls.

## 6. Non-goals
- Implementing a backend or database.
- Supporting multiplayer.
- Implementing a "wrap-around" board (the snake must die if it hits a wall).
- Using any external UI libraries or game engines.
