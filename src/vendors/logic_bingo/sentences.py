from abc import abstractmethod, ABC
from typing import Tuple, List
import numpy as np
from numpy._typing import NDArray
from .enums import *


class Sentence(ABC):
    PARAM_TYPES: List
    UNIQUE: bool
    UNIQUE_ID: bool

    def __init__(self, position: Tuple[int, int]):
        self.position = position

    @abstractmethod
    def __str__(self):
        pass

    @property
    @abstractmethod
    def unique_id(self):
        pass

    @abstractmethod
    def execute(self, matrix: NDArray[np.int_]) -> int:
        pass

    @abstractmethod
    def execute_partial(self, matrix: NDArray[np.int_]) -> int:
        pass

    def dependencies(self, matrix_size: int) -> set[Tuple[int, int]]:
        """Return every cell that can affect this sentence.

        Global sentences deliberately use the conservative default. The solver
        uses this only to decide which constraints need revisiting, so declaring
        too many dependencies is safe while omitting one is not.
        """
        return {
            (row, col)
            for row in range(matrix_size)
            for col in range(matrix_size)
        }


def _count_bounds(values: NDArray[np.int_]) -> Tuple[int, int]:
    """Return the minimum and maximum number of ones in a partial array."""
    flat = np.asarray(values).reshape(-1)
    minimum = int(np.sum(flat == 1))
    maximum = minimum + int(np.sum((flat != 0) & (flat != 1)))
    return minimum, maximum


def _compare(left: int, comparison: ComparisonType, right: int) -> bool:
    if comparison == ComparisonType.EQUAL:
        return left == right
    if comparison == ComparisonType.LESS_EQUAL:
        return left <= right
    if comparison == ComparisonType.GREATER_EQUAL:
        return left >= right
    if comparison == ComparisonType.LESS:
        return left < right
    if comparison == ComparisonType.GREATER:
        return left > right
    raise ValueError(f'Unsupported comparison: {comparison}')


def _comparison_possibilities(
    minimum: int,
    maximum: int,
    comparison: ComparisonType,
    target: int,
) -> Tuple[bool, bool]:
    outcomes = {
        _compare(value, comparison, target)
        for value in range(minimum, maximum + 1)
    }
    return True in outcomes, False in outcomes


class ChooseThis(Sentence):
    PARAM_TYPES: List = []
    UNIQUE = False
    UNIQUE_ID = False

    def __init__(self, position):
        super().__init__(position)

    def __str__(self):
        return '这个格子打勾'

    @property
    def unique_id(self):
        return

    def execute(self, matrix: NDArray[np.int_]) -> int:
        r, c = self.position
        return int(matrix[r, c])

    def execute_partial(self, matrix: NDArray[np.int_]) -> Tuple[bool, bool]:
        r, c = self.position
        value = matrix[r, c]
        if value in [0, 1]:
            return value == 1, value == 0
        return True, True

    def dependencies(self, matrix_size: int) -> set[Tuple[int, int]]:
        return {self.position}


class LineFull(Sentence):
    PARAM_TYPES: List = [PositionIndex, LineType]
    UNIQUE = False
    UNIQUE_ID = True

    def __init__(self, position, line_number: PositionIndex, axis: LineType):
        super().__init__(position)
        self.line_number = line_number
        self.axis = axis
        if self.line_number == PositionIndex.SELF:
            if self.axis == LineType.ROW:
                self.normalized_line_number = PositionIndex(self.position[0])
            else:
                self.normalized_line_number = PositionIndex(self.position[1])
        else:
            self.normalized_line_number = self.line_number
        self._unique_id = (self.__class__.__name__, self.normalized_line_number, self.axis.value)

    def __str__(self):
        return (
            f'{'该格所在' if self.line_number == PositionIndex.SELF else '第' + str(self.line_number.value + 1)}'
            f'{self.axis.value}可连成一线'
        )

    @property
    def unique_id(self):
        return self._unique_id

    def execute(self, matrix: NDArray[np.int_]) -> int:
        line_to_check = self.normalized_line_number.value
        n = matrix.shape[0]
        if self.axis == LineType.ROW:
            return 1 if np.all(matrix[line_to_check, :] == 1) else 0
        elif self.axis == LineType.COLUMN:
            return 1 if np.all(matrix[:, line_to_check] == 1) else 0

    def execute_partial(self, matrix: NDArray[np.int_]) -> Tuple[bool, bool]:
        line_to_check = self.normalized_line_number.value
        if self.axis == LineType.ROW:
            row = matrix[line_to_check, :]
            possible_true = not np.any(row == 0)
            possible_false = not np.all(row == 1)
        elif self.axis == LineType.COLUMN:
            col = matrix[:, line_to_check]
            possible_true = not np.any(col == 0)
            possible_false = not np.all(col == 1)
        else:
            return True, True
        return bool(possible_true), bool(possible_false)

    def dependencies(self, matrix_size: int) -> set[Tuple[int, int]]:
        line_to_check = self.normalized_line_number.value
        if self.axis == LineType.ROW:
            return {(line_to_check, col) for col in range(matrix_size)}
        if self.axis == LineType.COLUMN:
            return {(row, line_to_check) for row in range(matrix_size)}
        return set()


class DiagonalFull(Sentence):
    PARAM_TYPES: List = [DiagonalType]
    UNIQUE = False
    UNIQUE_ID = True

    def __init__(self, position, diag_type: DiagonalType):
        super().__init__(position)
        self.diag_type = diag_type
        if self.diag_type == DiagonalType.AUTO:
            n = 5
            r, c = self.position
            if r == c and r + c == n - 1:
                self.normalized_diag_type = DiagonalType.BOTH
            elif r == c:
                self.normalized_diag_type = DiagonalType.MAIN
            elif r + c == n - 1:
                self.normalized_diag_type = DiagonalType.ANTI
            else:
                raise ValueError
        else:
            self.normalized_diag_type = self.diag_type
        self._unique_id = (self.__class__.__name__, self.normalized_diag_type)

    def __str__(self):
        return f'{self.diag_type.value}可连成一线'

    @property
    def unique_id(self):
        return self._unique_id

    def execute(self, matrix: NDArray[np.int_]) -> int:
        n = matrix.shape[0]
        r, c = self.position
        if self.diag_type == DiagonalType.AUTO:
            on_main_diag = (r == c)
            on_anti_diag = (r + c == n - 1)
            if not (on_main_diag or on_anti_diag):
                return 0
            main_diag_full = True
            if on_main_diag:
                main_diag_full = np.all(np.diag(matrix) == 1)
            anti_diag_full = True
            if on_anti_diag:
                anti_diag_full = np.all(np.diag(np.fliplr(matrix)) == 1)
            if on_main_diag and on_anti_diag:
                return 1 if (main_diag_full and anti_diag_full) else 0
            elif on_main_diag:
                return 1 if main_diag_full else 0
            else:
                return 1 if anti_diag_full else 0
        elif self.diag_type == DiagonalType.MAIN:
            return 1 if np.all(np.diag(matrix) == 1) else 0
        elif self.diag_type == DiagonalType.ANTI:
            return 1 if np.all(np.diag(np.fliplr(matrix)) == 1) else 0

    def execute_partial(self, matrix: NDArray[np.int_]) -> Tuple[bool, bool]:
        diag_type = self.normalized_diag_type
        values = []

        if diag_type in (DiagonalType.MAIN, DiagonalType.BOTH):
            values.extend(np.diag(matrix).tolist())
        if diag_type in (DiagonalType.ANTI, DiagonalType.BOTH):
            values.extend(np.diag(np.fliplr(matrix)).tolist())
        if not values:
            return True, True

        values_array = np.asarray(values)
        possible_true = not np.any(values_array == 0)
        possible_false = not np.all(values_array == 1)
        return bool(possible_true), bool(possible_false)

    def dependencies(self, matrix_size: int) -> set[Tuple[int, int]]:
        dependencies = set()
        if self.normalized_diag_type in (DiagonalType.MAIN, DiagonalType.BOTH):
            dependencies.update((index, index) for index in range(matrix_size))
        if self.normalized_diag_type in (DiagonalType.ANTI, DiagonalType.BOTH):
            dependencies.update(
                (index, matrix_size - 1 - index)
                for index in range(matrix_size)
            )
        return dependencies


class HowMany(Sentence):
    PARAM_TYPES: List = [(5, 17), ComparisonType]
    UNIQUE = False
    UNIQUE_ID = False

    def __init__(self, position: Tuple[int, int], number: int, comp_type: ComparisonType):
        super().__init__(position)
        self.number = number
        self.comp_type = comp_type

    def __str__(self):
        return f'打勾格子总数{self.comp_type.value}{self.number}'

    @property
    def unique_id(self):
        return

    def execute(self, matrix: NDArray[np.int_]) -> int:
        ones_count = np.sum(matrix == 1)
        if self.comp_type == ComparisonType.EQUAL:
            return 1 if ones_count == self.number else 0
        elif self.comp_type == ComparisonType.LESS_EQUAL:
            return 1 if ones_count <= self.number else 0
        elif self.comp_type == ComparisonType.GREATER_EQUAL:
            return 1 if ones_count >= self.number else 0
        elif self.comp_type == ComparisonType.LESS:
            return 1 if ones_count < self.number else 0
        elif self.comp_type == ComparisonType.GREATER:
            return 1 if ones_count > self.number else 0

    def execute_partial(self, matrix: NDArray[np.int_]) -> Tuple[bool, bool]:
        minimum, maximum = _count_bounds(matrix)
        return _comparison_possibilities(
            minimum, maximum, self.comp_type, self.number
        )


class NeighborhoodCount(Sentence):
    PARAM_TYPES: List = [(0, 8), ComparisonType]
    UNIQUE = False
    UNIQUE_ID = False

    def __init__(self, position, number: int, comp_type: ComparisonType):
        super().__init__(position)
        self.number = number
        self.comp_type = comp_type

    def __str__(self):
        return f'该格周围打勾格子总数{self.comp_type.value}{self.number}'

    @property
    def unique_id(self):
        return

    def execute(self, matrix: NDArray[np.int_]) -> int:
        r, c = self.position
        n = matrix.shape[0]
        dr = [-1, -1, -1, 0, 0, 1, 1, 1]
        dc = [-1, 0, 1, -1, 1, -1, 0, 1]
        count = 0
        for i in range(8):
            nr, nc = r + dr[i], c + dc[i]
            if 0 <= nr < n and 0 <= nc < n and matrix[nr, nc] == 1:
                count += 1
        if self.comp_type == ComparisonType.EQUAL:
            return 1 if count == self.number else 0
        elif self.comp_type == ComparisonType.GREATER_EQUAL:
            return 1 if count >= self.number else 0
        elif self.comp_type == ComparisonType.LESS_EQUAL:
            return 1 if count <= self.number else 0
        elif self.comp_type == ComparisonType.GREATER:
            return 1 if count > self.number else 0
        elif self.comp_type == ComparisonType.LESS:
            return 1 if count < self.number else 0

    def execute_partial(self, matrix: NDArray[np.int_]) -> Tuple[bool, bool]:
        r, c = self.position
        n = matrix.shape[0]
        values = [
            matrix[nr, nc]
            for nr in range(max(0, r - 1), min(n, r + 2))
            for nc in range(max(0, c - 1), min(n, c + 2))
            if (nr, nc) != (r, c)
        ]
        minimum, maximum = _count_bounds(np.asarray(values))
        return _comparison_possibilities(
            minimum, maximum, self.comp_type, self.number
        )

    def dependencies(self, matrix_size: int) -> set[Tuple[int, int]]:
        r, c = self.position
        return {
            (nr, nc)
            for nr in range(max(0, r - 1), min(matrix_size, r + 2))
            for nc in range(max(0, c - 1), min(matrix_size, c + 2))
            if (nr, nc) != (r, c)
        }


class ExistsNeighborhoodCount(Sentence):
    PARAM_TYPES: List = [(0, 8), ComparisonType]
    UNIQUE = True
    UNIQUE_ID = False

    def __init__(self, position, number: int, comp_type: ComparisonType):
        super().__init__(position)
        self.number = number
        self.comp_type = comp_type

    def __str__(self):
        return f'存在格子周围打勾格子总数{self.comp_type.value}{self.number}'

    @property
    def unique_id(self):
        return

    def execute(self, matrix: NDArray[np.int_]) -> int:
        n = matrix.shape[0]
        dr = [-1, -1, -1, 0, 0, 1, 1, 1]
        dc = [-1, 0, 1, -1, 1, -1, 0, 1]
        for r in range(n):
            for c in range(n):
                count = 0
                for i in range(8):
                    nr, nc = r + dr[i], c + dc[i]
                    if 0 <= nr < n and 0 <= nc < n and matrix[nr, nc] == 1:
                        count += 1
                if self.comp_type == ComparisonType.EQUAL and count == self.number:
                    return 1
                elif self.comp_type == ComparisonType.GREATER_EQUAL and count >= self.number:
                    return 1
                elif self.comp_type == ComparisonType.LESS_EQUAL and count <= self.number:
                    return 1
                elif self.comp_type == ComparisonType.GREATER and count > self.number:
                    return 1
                elif self.comp_type == ComparisonType.LESS and count < self.number:
                    return 1
        return 0

    def execute_partial(self, matrix: NDArray[np.int_]) -> Tuple[bool, bool]:
        n = matrix.shape[0]
        neighborhood_possibilities = []
        for r in range(n):
            for c in range(n):
                values = [
                    matrix[nr, nc]
                    for nr in range(max(0, r - 1), min(n, r + 2))
                    for nc in range(max(0, c - 1), min(n, c + 2))
                    if (nr, nc) != (r, c)
                ]
                minimum, maximum = _count_bounds(np.asarray(values))
                neighborhood_possibilities.append(
                    _comparison_possibilities(
                        minimum, maximum, self.comp_type, self.number
                    )
                )

        possible_true = any(item[0] for item in neighborhood_possibilities)
        # With overlapping neighborhoods this may retain an impossible value,
        # but it never discards a possible one. Complete assignments are checked
        # exactly by the solver.
        possible_false = all(item[1] for item in neighborhood_possibilities)
        return possible_true, possible_false


class CenterIsOne(Sentence):
    PARAM_TYPES: List = []
    UNIQUE = True
    UNIQUE_ID = False

    def __init__(self, position):
        super().__init__(position)

    def __str__(self):
        return f'中心格子打勾'

    @property
    def unique_id(self):
        return

    def execute(self, matrix: NDArray[np.int_]) -> int:
        n = matrix.shape[0]
        center = n // 2
        if n % 2 == 1:
            return 1 if matrix[center, center] == 1 else 0
        else:
            return 1 if (
                matrix[center - 1, center - 1] == 1 or
                matrix[center - 1, center] == 1 or
                matrix[center, center - 1] == 1 or
                matrix[center, center] == 1
            ) else 0

    def execute_partial(self, matrix: NDArray[np.int_]) -> Tuple[bool, bool]:
        n = matrix.shape[0]
        if n % 2 == 1:
            center = n // 2
            value = matrix[center, center]
            if value in [0, 1]:
                return value == 1, value == 0
            else:
                return True, True
        else:
            centers = [
                (n // 2 - 1, n // 2 - 1),
                (n // 2 - 1, n // 2),
                (n // 2, n // 2 - 1),
                (n // 2, n // 2)
            ]
            possible_true = any(matrix[r, c] != 0 for r, c in centers)
            possible_false = all(matrix[r, c] != 1 for r, c in centers)
            return possible_true, possible_false

    def dependencies(self, matrix_size: int) -> set[Tuple[int, int]]:
        center = matrix_size // 2
        if matrix_size % 2 == 1:
            return {(center, center)}
        return {
            (center - 1, center - 1),
            (center - 1, center),
            (center, center - 1),
            (center, center),
        }


class CornersCount(Sentence):
    PARAM_TYPES: List = [(0, 4)]
    UNIQUE = True
    UNIQUE_ID = False

    def __init__(self, position, number: int):
        super().__init__(position)
        self.number = number

    def __str__(self):
        return f'四角恰有{self.number}个格子打勾'

    @property
    def unique_id(self):
        return

    def execute(self, matrix: NDArray[np.int_]) -> int:
        n = matrix.shape[0]
        corners = [
            matrix[0, 0],
            matrix[0, n - 1],
            matrix[n - 1, 0],
            matrix[n - 1, n - 1]
        ]
        count = sum(1 for corner in corners if corner == 1)
        return 1 if count == self.number else 0

    def execute_partial(self, matrix: NDArray[np.int_]) -> Tuple[bool, bool]:
        n = matrix.shape[0]
        corners = np.asarray([
            matrix[0, 0],
            matrix[0, n - 1],
            matrix[n - 1, 0],
            matrix[n - 1, n - 1],
        ])
        minimum, maximum = _count_bounds(corners)
        return _comparison_possibilities(
            minimum, maximum, ComparisonType.EQUAL, self.number
        )

    def dependencies(self, matrix_size: int) -> set[Tuple[int, int]]:
        return {
            (0, 0),
            (0, matrix_size - 1),
            (matrix_size - 1, 0),
            (matrix_size - 1, matrix_size - 1),
        }


class LineExtreme(Sentence):
    PARAM_TYPES: List = [PositionIndex, LineType, ExtremeType]
    UNIQUE = False
    UNIQUE_ID = True

    def __init__(self, position, line_number: PositionIndex, axis: LineType, extreme_type: ExtremeType):
        super().__init__(position)
        self.line_number = line_number
        self.axis = axis
        if self.axis == LineType.DIAGONAL:
            raise ValueError
        self.extreme_type = extreme_type
        if self.line_number == PositionIndex.SELF:
            if self.axis == LineType.ROW:
                self.normalized_line_number = PositionIndex(self.position[0])
            else:
                self.normalized_line_number = PositionIndex(self.position[1])
        else:
            self.normalized_line_number = self.line_number
        self._unique_id = (
            self.__class__.__name__, self.normalized_line_number, self.axis.value, self.extreme_type.value
        )

    def __str__(self):
        return (f'{'该格所在' if self.line_number == PositionIndex.SELF else '第' + str(self.line_number.value + 1)}'
                f'{self.axis.value}是打勾格子{self.extreme_type.value}的{self.axis.value}')

    @property
    def unique_id(self):
        return self._unique_id

    def execute(self, matrix: NDArray[np.int_]) -> int:
        n = matrix.shape[0]
        if self.axis == LineType.ROW:
            counts = np.sum(matrix, axis=1)
        elif self.axis == LineType.COLUMN:
            counts = np.sum(matrix, axis=0)
        else:
            return 0
        target_count = counts[self.normalized_line_number.value]
        if self.extreme_type == ExtremeType.MIN:
            min_count = np.min(counts)
            min_indices = np.where(counts == min_count)[0]
            return 1 if target_count == min_count and len(min_indices) == 1 else 0
        elif self.extreme_type == ExtremeType.MAX:
            max_count = np.max(counts)
            max_indices = np.where(counts == max_count)[0]
            return 1 if target_count == max_count and len(max_indices) == 1 else 0
        return 0

    def execute_partial(self, matrix: NDArray[np.int_]) -> Tuple[bool, bool]:
        n = matrix.shape[0]
        if self.axis == LineType.ROW:
            bounds = [_count_bounds(matrix[index, :]) for index in range(n)]
        elif self.axis == LineType.COLUMN:
            bounds = [_count_bounds(matrix[:, index]) for index in range(n)]
        else:
            return False, True

        target_index = self.normalized_line_number.value
        target_minimum, target_maximum = bounds[target_index]
        other_bounds = [
            bound for index, bound in enumerate(bounds)
            if index != target_index
        ]

        if self.extreme_type == ExtremeType.MAX:
            possible_true = any(
                all(other_minimum < target for other_minimum, _ in other_bounds)
                for target in range(target_minimum, target_maximum + 1)
            )
            possible_false = any(
                any(other_maximum >= target for _, other_maximum in other_bounds)
                for target in range(target_minimum, target_maximum + 1)
            )
        else:
            possible_true = any(
                all(other_maximum > target for _, other_maximum in other_bounds)
                for target in range(target_minimum, target_maximum + 1)
            )
            possible_false = any(
                any(other_minimum <= target for other_minimum, _ in other_bounds)
                for target in range(target_minimum, target_maximum + 1)
            )
        return possible_true, possible_false


class RowColComparison(Sentence):
    PARAM_TYPES: List = [ComparisonType]
    UNIQUE = False
    UNIQUE_ID = False

    def __init__(self, position, comp_type: ComparisonType):
        super().__init__(position)
        self.comp_type = comp_type

    def __str__(self):
        return f'该格所在行打勾格子数量{self.comp_type.value}所在列'

    @property
    def unique_id(self):
        return

    def execute(self, matrix: NDArray[np.int_]) -> int:
        r, c = self.position
        row_count = np.sum(matrix[r, :])
        col_count = np.sum(matrix[:, c])
        if self.comp_type == ComparisonType.GREATER:
            return 1 if row_count > col_count else 0
        elif self.comp_type == ComparisonType.LESS:
            return 1 if row_count < col_count else 0
        elif self.comp_type == ComparisonType.EQUAL:
            return 1 if row_count == col_count else 0
        elif self.comp_type == ComparisonType.GREATER_EQUAL:
            return 1 if row_count >= col_count else 0
        elif self.comp_type == ComparisonType.LESS_EQUAL:
            return 1 if row_count <= col_count else 0

    def execute_partial(self, matrix: NDArray[np.int_]) -> Tuple[bool, bool]:
        r, c = self.position
        row_minimum, row_maximum = _count_bounds(matrix[r, :])
        col_minimum, col_maximum = _count_bounds(matrix[:, c])
        outcomes = {
            _compare(row_count, self.comp_type, col_count)
            for row_count in range(row_minimum, row_maximum + 1)
            for col_count in range(col_minimum, col_maximum + 1)
        }
        return True in outcomes, False in outcomes

    def dependencies(self, matrix_size: int) -> set[Tuple[int, int]]:
        r, c = self.position
        return (
            {(r, col) for col in range(matrix_size)}
            | {(row, c) for row in range(matrix_size)}
        )


class TwoByTwoSubMatrix(Sentence):
    PARAM_TYPES: List = [SubMatrixType]
    UNIQUE = True
    UNIQUE_ID = False

    def __init__(self, position, sub_type: SubMatrixType):
        super().__init__(position)
        self.sub_type = sub_type

    def __str__(self):
        return f'存在2*2的{self.sub_type.value}矩阵'

    @property
    def unique_id(self):
        return

    def execute(self, matrix: NDArray[np.int_]) -> int:
        n = matrix.shape[0]
        for i in range(n - 1):
            for j in range(n - 1):
                sub_matrix = matrix[i:i + 2, j:j + 2]
                if self.sub_type == SubMatrixType.ONES and np.all(sub_matrix == 1):
                    return 1
                elif self.sub_type == SubMatrixType.ZEROS and np.all(sub_matrix == 0):
                    return 1
        return 0

    def execute_partial(self, matrix: NDArray[np.int_]) -> Tuple[bool, bool]:
        n = matrix.shape[0]
        target = 1 if self.sub_type == SubMatrixType.ONES else 0
        opposite = 1 - target
        possible_true = False
        forced_true = False

        for i in range(n - 1):
            for j in range(n - 1):
                sub_matrix = matrix[i:i + 2, j:j + 2]
                if not np.any(sub_matrix == opposite):
                    possible_true = True
                if np.all(sub_matrix == target):
                    forced_true = True

        return possible_true, not forced_true
