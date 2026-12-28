from collections import deque
from dataclasses import dataclass
from threading import RLock
from typing import Iterable, Optional, Sequence

import numpy as np
from numpy._typing import NDArray

from .sentences import Sentence


CAN_ZERO = 0b01
CAN_ONE = 0b10
BOTH = CAN_ZERO | CAN_ONE

Cell = tuple[int, int]
WinningLine = tuple[Cell, ...]


@dataclass(frozen=True)
class FeasibilityResult:
    feasible: bool
    solution: Optional[NDArray[np.int_]] = None
    winning_line: Optional[WinningLine] = None
    explored_nodes: int = 0


@dataclass(frozen=True)
class SearchStep:
    row: int
    col: int
    value: int
    forced: bool = False


class _DomainState:
    def __init__(self, domains: Sequence[int], size: int):
        self.domains = list(domains)
        self.size = size
        self.trail: list[tuple[int, int]] = []

    @classmethod
    def from_matrix(cls, matrix: NDArray[np.int_]) -> "_DomainState":
        size = matrix.shape[0]
        domains = []
        for value in matrix.reshape(-1):
            if value == 0:
                domains.append(CAN_ZERO)
            elif value == 1:
                domains.append(CAN_ONE)
            else:
                domains.append(BOTH)
        return cls(domains, size)

    def mark(self) -> int:
        return len(self.trail)

    def rollback(self, mark: int) -> None:
        while len(self.trail) > mark:
            index, old_domain = self.trail.pop()
            self.domains[index] = old_domain

    def restrict(self, index: int, allowed: int) -> bool:
        old_domain = self.domains[index]
        new_domain = old_domain & allowed
        if new_domain == 0:
            return False
        if new_domain != old_domain:
            self.trail.append((index, old_domain))
            self.domains[index] = new_domain
        return True

    def is_complete(self) -> bool:
        return all(domain != BOTH for domain in self.domains)

    def to_partial_matrix(self) -> NDArray[np.int_]:
        values = [
            0 if domain == CAN_ZERO else 1 if domain == CAN_ONE else -1
            for domain in self.domains
        ]
        return np.asarray(values, dtype=int).reshape((self.size, self.size))

    def key(self) -> tuple[int, int]:
        fixed_mask = 0
        ones_mask = 0
        for index, domain in enumerate(self.domains):
            bit = 1 << index
            if domain != BOTH:
                fixed_mask |= bit
            if domain == CAN_ONE:
                ones_mask |= bit
        return fixed_mask, ones_mask


def matches_fixed_cells(
    solution: Optional[NDArray[np.int_]],
    user_matrix: NDArray[np.int_],
) -> bool:
    if solution is None or solution.shape != user_matrix.shape:
        return False
    fixed = (user_matrix == 0) | (user_matrix == 1)
    return bool(np.all(solution[fixed] == user_matrix[fixed]))


class BingoSolver:
    """Find a completion without changing any user-assigned cell.

    The solver branches over the finite set of possible Bingo lines, then uses
    sentence-domain propagation and depth-first search. A failed-state cache is
    retained for the lifetime of one puzzle, making repeated interactive checks
    cheaper as the user adds or removes assumptions.
    """

    def __init__(self, sentences: Sequence[Sequence[Sentence]], size: int):
        self.size = size
        self.sentences = [
            sentences[row][col]
            for row in range(size)
            for col in range(size)
        ]
        if len(self.sentences) != size * size or any(
            sentence is None for sentence in self.sentences
        ):
            raise ValueError('The sentence matrix must be complete and square.')

        self.lines = self._build_lines()
        self.watchers: list[set[int]] = [
            set() for _ in range(size * size)
        ]
        for constraint_index, sentence in enumerate(self.sentences):
            dependencies = sentence.dependencies(size)
            dependencies.add(self._cell(constraint_index))
            for row, col in dependencies:
                self.watchers[self._index(row, col)].add(constraint_index)

        self.impact = [len(watchers) for watchers in self.watchers]
        self.unsat_cache: set[tuple[int, int]] = set()
        self._lock = RLock()
        self._explored_nodes = 0

    def clear_cache(self) -> None:
        with self._lock:
            self.unsat_cache.clear()

    def find_completion(
        self,
        user_matrix: NDArray[np.int_],
        preferred_solution: Optional[NDArray[np.int_]] = None,
        extra_assignment: Optional[tuple[int, int, int]] = None,
    ) -> FeasibilityResult:
        """Return any valid completion compatible with the supplied assumptions."""
        with self._lock:
            board = self._validate_and_copy(user_matrix)
            if extra_assignment is not None:
                row, col, value = extra_assignment
                if value not in (0, 1):
                    raise ValueError('An extra assignment must be zero or one.')
                current = int(board[row, col])
                if current in (0, 1) and current != value:
                    return FeasibilityResult(feasible=False)
                board[row, col] = value

            self._explored_nodes = 0
            if (
                preferred_solution is not None
                and matches_fixed_cells(preferred_solution, board)
                and self._is_solution(preferred_solution)
            ):
                return FeasibilityResult(
                    feasible=True,
                    solution=preferred_solution.copy(),
                    winning_line=self.find_winning_line(preferred_solution),
                    explored_nodes=0,
                )

            preferred = (
                preferred_solution
                if preferred_solution is not None
                and preferred_solution.shape == board.shape
                else None
            )
            viable_lines = self._ordered_viable_lines(board, preferred)

            for winning_line in viable_lines:
                state = _DomainState.from_matrix(board)
                line_is_compatible = True
                for row, col in winning_line:
                    if not state.restrict(self._index(row, col), CAN_ONE):
                        line_is_compatible = False
                        break
                if not line_is_compatible:
                    continue

                if not self._propagate(state, range(self.size * self.size)):
                    continue

                solution = self._dfs(state, preferred)
                if solution is not None:
                    return FeasibilityResult(
                        feasible=True,
                        solution=solution,
                        winning_line=self.find_winning_line(solution),
                        explored_nodes=self._explored_nodes,
                    )

            return FeasibilityResult(
                feasible=False,
                explored_nodes=self._explored_nodes,
            )

    def build_path(
        self,
        user_matrix: NDArray[np.int_],
        solution: NDArray[np.int_],
        winning_line: Optional[WinningLine] = None,
    ) -> list[SearchStep]:
        """Build a monotonic path whose every prefix retains `solution` as a witness."""
        board = self._validate_and_copy(user_matrix)
        if not matches_fixed_cells(solution, board) or not self._is_solution(solution):
            raise ValueError('The supplied solution is not a compatible witness.')

        line_cells = set(winning_line or self.find_winning_line(solution) or ())
        steps = [
            SearchStep(row, col, int(solution[row, col]))
            for row in range(self.size)
            for col in range(self.size)
            if int(board[row, col]) not in (0, 1)
        ]
        steps.sort(
            key=lambda step: (
                (step.row, step.col) not in line_cells,
                -self.impact[self._index(step.row, step.col)],
                step.row,
                step.col,
            )
        )
        return steps

    def next_step(
        self,
        user_matrix: NDArray[np.int_],
        solution: NDArray[np.int_],
        winning_line: Optional[WinningLine] = None,
        classify_forced: bool = True,
    ) -> Optional[SearchStep]:
        path = self.build_path(user_matrix, solution, winning_line)
        if not path:
            return None

        step = path[0]
        if not classify_forced:
            return step

        opposite = 1 - step.value
        alternate = self.find_completion(
            user_matrix,
            extra_assignment=(step.row, step.col, opposite),
        )
        return SearchStep(
            row=step.row,
            col=step.col,
            value=step.value,
            forced=not alternate.feasible,
        )

    def find_winning_line(
        self,
        matrix: NDArray[np.int_],
    ) -> Optional[WinningLine]:
        for line in self.lines:
            if all(int(matrix[row, col]) == 1 for row, col in line):
                return line
        return None

    def _dfs(
        self,
        state: _DomainState,
        preferred_solution: Optional[NDArray[np.int_]],
    ) -> Optional[NDArray[np.int_]]:
        self._explored_nodes += 1
        key = state.key()
        if key in self.unsat_cache:
            return None

        if state.is_complete():
            matrix = state.to_partial_matrix()
            if self._is_solution(matrix):
                return matrix
            self.unsat_cache.add(key)
            return None

        index = self._choose_branch_index(state)
        row, col = self._cell(index)
        values = [1, 0]
        if preferred_solution is not None:
            preferred_value = int(preferred_solution[row, col])
            if preferred_value in (0, 1):
                values = [preferred_value, 1 - preferred_value]

        for value in values:
            mark = state.mark()
            mask = CAN_ONE if value == 1 else CAN_ZERO
            if state.restrict(index, mask) and self._propagate(
                state, self.watchers[index]
            ):
                result = self._dfs(state, preferred_solution)
                if result is not None:
                    return result
            state.rollback(mark)

        self.unsat_cache.add(key)
        return None

    def _propagate(
        self,
        state: _DomainState,
        initial_constraints: Iterable[int],
    ) -> bool:
        queue = deque(initial_constraints)
        queued = set(queue)

        while queue:
            constraint_index = queue.popleft()
            queued.discard(constraint_index)
            sentence = self.sentences[constraint_index]
            domain = state.domains[constraint_index]
            partial = state.to_partial_matrix()
            row, col = self._cell(constraint_index)
            supported = 0

            if domain & CAN_ZERO:
                partial[row, col] = 0
                possible_true, possible_false = sentence.execute_partial(partial)
                if bool(possible_false):
                    supported |= CAN_ZERO

            if domain & CAN_ONE:
                partial[row, col] = 1
                possible_true, possible_false = sentence.execute_partial(partial)
                if bool(possible_true):
                    supported |= CAN_ONE

            old_domain = state.domains[constraint_index]
            if not state.restrict(constraint_index, supported):
                return False

            if state.domains[constraint_index] != old_domain:
                for affected in self.watchers[constraint_index]:
                    if affected not in queued:
                        queue.append(affected)
                        queued.add(affected)

        return True

    def _choose_branch_index(self, state: _DomainState) -> int:
        unresolved = [
            index for index, domain in enumerate(state.domains)
            if domain == BOTH
        ]
        return max(unresolved, key=lambda index: (self.impact[index], -index))

    def _is_solution(self, matrix: NDArray[np.int_]) -> bool:
        if matrix.shape != (self.size, self.size):
            return False
        if np.any((matrix != 0) & (matrix != 1)):
            return False
        if self.find_winning_line(matrix) is None:
            return False
        for index, sentence in enumerate(self.sentences):
            row, col = self._cell(index)
            if sentence.execute(matrix) != int(matrix[row, col]):
                return False
        return True

    def _ordered_viable_lines(
        self,
        board: NDArray[np.int_],
        preferred_solution: Optional[NDArray[np.int_]],
    ) -> list[WinningLine]:
        viable = [
            line for line in self.lines
            if all(int(board[row, col]) != 0 for row, col in line)
        ]

        def priority(line: WinningLine) -> tuple[int, int, int]:
            preferred = int(
                preferred_solution is not None
                and all(
                    int(preferred_solution[row, col]) == 1
                    for row, col in line
                )
            )
            ones = sum(int(board[row, col]) == 1 for row, col in line)
            unknowns = sum(
                int(board[row, col]) not in (0, 1) for row, col in line
            )
            return -preferred, -ones, unknowns

        viable.sort(key=priority)
        return viable

    def _build_lines(self) -> list[WinningLine]:
        lines = [
            tuple((row, col) for col in range(self.size))
            for row in range(self.size)
        ]
        lines.extend(
            tuple((row, col) for row in range(self.size))
            for col in range(self.size)
        )
        lines.append(tuple((index, index) for index in range(self.size)))
        lines.append(
            tuple((index, self.size - 1 - index) for index in range(self.size))
        )
        return lines

    def _validate_and_copy(
        self,
        matrix: NDArray[np.int_],
    ) -> NDArray[np.int_]:
        board = np.asarray(matrix, dtype=int)
        if board.shape != (self.size, self.size):
            raise ValueError(
                f'Expected a {self.size}x{self.size} matrix, got {board.shape}.'
            )
        if np.any(~np.isin(board, [-1, 0, 1, 2])):
            raise ValueError('Matrix values must be -1, 0, 1, or 2.')
        return board.copy()

    def _index(self, row: int, col: int) -> int:
        return row * self.size + col

    def _cell(self, index: int) -> Cell:
        return divmod(index, self.size)
