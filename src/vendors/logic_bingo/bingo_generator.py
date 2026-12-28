import time
import random
import numpy as np
from enum import Enum
import matplotlib.pyplot as plt
from typing import Tuple, List, Optional, Generator, Set
from numpy._typing import NDArray
from .sentences import Sentence, LineFull, DiagonalFull
from .enums import DiagonalType, PositionIndex, LineType


plt.rcParams['font.sans-serif'] = ['SimHei', 'Microsoft YaHei', 'DejaVu Sans']
plt.rcParams['axes.unicode_minus'] = False


class BingoGenerator:
    all_sentence_classes = [cls for cls in Sentence.__subclasses__() if cls != Sentence]

    def __init__(self, number=5):
        self.number = number
        self.matrix: np.ndarray = np.full((self.number, self.number), -1, dtype=int)
        self.generate_special_matrix()
        self.sentences: List[List[Optional[Sentence]]] = [[None] * self.number for _ in range(self.number)]
        self.used_unique_classes: Set[type] = set()
        self.used_unique_ids: Set[Tuple] = set()
        if not self.generate_sentences():
            raise RuntimeError('Unable to generate a complete sentence matrix.')

    def clean(self):
        self.matrix: np.ndarray = np.full((self.number, self.number), -1, dtype=int)
        self.generate_special_matrix()
        self.sentences: List[List[Optional[Sentence]]] = [[None] * self.number for _ in range(self.number)]
        self.used_unique_classes.clear()
        self.used_unique_ids.clear()
        if not self.generate_sentences():
            raise RuntimeError('Unable to generate a complete sentence matrix.')

    def generate_sentences(self) -> bool:
        for i in range(self.number):
            for j in range(self.number):
                if self.sentences[i][j] is None:
                    sentence_classes = self.all_sentence_classes.copy()
                    random.shuffle(sentence_classes)
                    for sentence_type in sentence_classes:
                        if sentence_type.UNIQUE and sentence_type in self.used_unique_classes:
                            continue
                        for params in self.backtrack_params(sentence_type.PARAM_TYPES, 0, []):
                            try:
                                sentence = sentence_type(*([(i, j)] + params))
                            except ValueError:
                                continue
                            if sentence_type.UNIQUE_ID and sentence.unique_id in self.used_unique_ids:
                                continue
                            if self.is_legal(sentence):
                                if sentence_type.UNIQUE:
                                    self.used_unique_classes.add(sentence_type)
                                if sentence_type.UNIQUE_ID:
                                    self.used_unique_ids.add(sentence.unique_id)
                                self.sentences[i][j] = sentence
                                if self.generate_sentences():
                                    return True
                                self.sentences[i][j] = None
                                if sentence_type.UNIQUE:
                                    self.used_unique_classes.remove(sentence_type)
                                if sentence_type.UNIQUE_ID:
                                    self.used_unique_ids.remove(sentence.unique_id)
                    return False
        return True

    def backtrack_params(self, param_types: List, index: int, path: List) -> Generator:
        if index == len(param_types):
            yield path
            return
        if isinstance(param_types[index], tuple):
            start, end = param_types[index]
            candidates = list(range(start, end))
            random.shuffle(candidates)
            for candidate in candidates:
                path.append(candidate)
                yield from self.backtrack_params(param_types, index + 1, path)
                path.pop()
        elif issubclass(param_types[index], Enum):
            candidates = list(param_types[index])
            random.shuffle(candidates)
            for candidate in candidates:
                path.append(candidate)
                yield from self.backtrack_params(param_types, index + 1, path)
                path.pop()

    def is_legal(self, sentence):
        return sentence.execute(self.matrix) == self.matrix[sentence.position[0], sentence.position[1]]

    def generate_special_matrix(self):
        matrix = np.zeros((self.number, self.number), dtype=int)
        option = random.choice([LineType.ROW, LineType.COLUMN, LineType.DIAGONAL])
        if option == LineType.ROW:
            row_idx = random.randint(0, self.number - 1)
            matrix[row_idx, :] = 1
        elif option == LineType.COLUMN:
            col_idx = random.randint(0, self.number - 1)
            matrix[:, col_idx] = 1
        elif option == LineType.DIAGONAL:
            if random.random() > 0.5:
                np.fill_diagonal(matrix, 1)
            else:
                for i in range(self.number):
                    matrix[i, self.number - 1 - i] = 1
        for i in range(self.number):
            for j in range(self.number):
                if random.random() > 0.5 and matrix[i, j] == 0:
                    temp_matrix = matrix.copy()
                    temp_matrix[i, j] = 1
                    rows_full = np.all(temp_matrix == 1, axis=1)
                    if np.sum(rows_full) > (1 if option == LineType.ROW else 0):
                        continue
                    cols_full = np.all(temp_matrix == 1, axis=0)
                    if np.sum(cols_full) > (1 if option == LineType.COLUMN else 0):
                        continue
                    if option != LineType.DIAGONAL:
                        main_diag_full = np.all(np.diag(temp_matrix) == 1)
                        anti_diag_full = np.all(np.diag(np.fliplr(temp_matrix)) == 1)
                        if main_diag_full or anti_diag_full:
                            continue
                    else:
                        main_diag_full = np.all(np.diag(temp_matrix) == 1)
                        anti_diag_full = np.all(np.diag(np.fliplr(temp_matrix)) == 1)
                        if main_diag_full and anti_diag_full:
                            continue
                    matrix[i, j] = 1
        self.matrix = matrix

    def check1(self, matrix: NDArray[np.int_]) -> bool:
        for i in range(self.number):
            for j in range(self.number):
                if self.sentences[i][j].execute(matrix) != matrix[i, j]:
                    return False
        return True

    def check_partial(self, matrix: NDArray[np.int_]) -> bool:
        for i in range(self.number):
            for j in range(self.number):
                if matrix[i, j] in [-1, 2]:
                    continue
                possible_true, possible_false = self.sentences[i][j].execute_partial(matrix)
                if matrix[i, j] == 1 and not possible_true:
                    print(i, j)
                    print(self.sentences[i][j])
                    return False
                elif matrix[i, j] == 0 and not possible_false:
                    print(i, j)
                    print(self.sentences[i][j])
                    return False
        return True

    @staticmethod
    def check2(matrix: NDArray[np.int_]) -> bool:
        if np.any(np.all(matrix == 1, axis=1)):
            return True
        if np.any(np.all(matrix == 1, axis=0)):
            return True
        if np.all(np.diag(matrix) == 1):
            return True
        if np.all(np.diag(np.fliplr(matrix)) == 1):
            return True
        return False

    def check(self, matrix: NDArray[np.int_]) -> Tuple[bool, str]:
        if not self.check2(matrix):
            return False, '您未能连成一线！'
        if not self.check1(matrix):
            return False, '您的逻辑有误！'
        return True, '您成功连成一线！'

    def find_line(self, input_matrix: NDArray[np.int_]):
        sentence_lines = set()
        for i in range(self.number):
            for j in range(self.number):
                if input_matrix[i, j]:
                    sentence = self.sentences[i][j]
                    if isinstance(sentence, LineFull):
                        sentence_lines.add((sentence.axis, sentence.normalized_line_number))
                    elif isinstance(sentence, DiagonalFull):
                        sentence_lines.add((LineType.DIAGONAL, sentence.normalized_diag_type))
        if sentence_lines:
            for line in sentence_lines:
                yield line
            return
        for i in PositionIndex:
            if i == PositionIndex.SELF:
                continue
            if 0 in input_matrix[i.value, :]:
                continue
            yield LineType.ROW, i
        for i in PositionIndex:
            if i == PositionIndex.SELF:
                continue
            if 0 in input_matrix[:, i.value]:
                continue
            yield LineType.COLUMN, i
        main_diagonal = np.diag(input_matrix)
        if 0 not in main_diagonal:
            yield LineType.DIAGONAL, DiagonalType.MAIN
            return
        anti_diagonal = np.diag(np.fliplr(input_matrix))
        if 0 not in anti_diagonal:
            yield LineType.DIAGONAL, DiagonalType.ANTI
            return

    def solve_backtrack(self, input_matrix: NDArray[np.int_], call_back, start_index: int = 0, delay: float = 0.1):
        n = self.number
        if not self.check_partial(input_matrix):
            return None
        if start_index == n * n:
            if self.check1(input_matrix):
                return input_matrix
            return None
        i = start_index // n
        j = start_index % n
        if input_matrix[i, j] in [0, 1]:
            result = self.solve_backtrack(input_matrix, call_back, start_index + 1, delay)
            if result is not None:
                return result
            return None
        if delay > 0:
            time.sleep(delay)
        for value in [0, 1]:
            input_matrix[i, j] = value
            call_back()
            result = self.solve_backtrack(input_matrix, call_back, start_index + 1, delay)
            if result is not None:
                return result
            input_matrix[i, j] = -1
            call_back()
        return None

    """
    def solve(self, input_matrix: NDArray[np.int_], call_back, delay: float = 0.5):
        print(f"找到 {len(list(self.find_line(input_matrix)))} 条可能的连线")

        def should_stop():
            return False
        for line_type, position in self.find_line(input_matrix):
            if should_stop():
                return None
            print(f'尝试方案 {line_type} {position}')
            back_up = input_matrix.copy()
            if line_type == LineType.ROW:
                row_index = position.value
                input_matrix[row_index, :] = 1
            elif line_type == LineType.COLUMN:
                col_index = position.value
                input_matrix[:, col_index] = 1
            elif line_type == LineType.DIAGONAL:
                if position == DiagonalType.MAIN:
                    np.fill_diagonal(input_matrix, 1)
                elif position == DiagonalType.ANTI:
                    for i in range(self.number):
                        input_matrix[i, self.number - 1 - i] = 1
            call_back()
            time.sleep(delay)
            if should_stop():
                return None
            if not self.check_partial(input_matrix):
                input_matrix = back_up
                call_back()
                time.sleep(delay)
                continue
            result = self.solve_backtrack(input_matrix.copy(), call_back, delay=delay / 5)
            if should_stop():
                return None
            if result is not None:
                return result
            input_matrix = back_up
            call_back()
            time.sleep(delay)
        return None
    """

    @staticmethod
    def plot_matrix(matrix: NDArray[np.int_]):
        plt.figure(figsize=(6, 6))
        plt.imshow(matrix, cmap='binary', interpolation='nearest')
        plt.title("Special Matrix Visualization")
        plt.xticks(range(len(matrix)))
        plt.yticks(range(len(matrix)))
        plt.grid(True, which='both', color='gray', linestyle='--', linewidth=0.5)
        plt.show()

    def plot_sentences_grid(self, color_mode=True):
        n = self.number
        fig, ax = plt.subplots(figsize=(12, 12))
        ax.set_xlim(0, n)
        ax.set_ylim(0, n)
        ax.set_aspect('equal')
        ax.set_xticks([])
        ax.set_yticks([])
        for i in range(n + 1):
            ax.axhline(i, color='black', linewidth=1)
            ax.axvline(i, color='black', linewidth=1)
        font_size = 18
        for i in range(n):
            for j in range(n):
                text = str(self.sentences[i][j])
                wrapped_text = ""
                for idx, char in enumerate(text):
                    wrapped_text += char
                    if (idx + 1) % 6 == 0 and idx < len(text) - 1:
                        wrapped_text += "\n"
                if color_mode:
                    text_color = 'green' if self.matrix[i, j] == 1 else 'red'
                else:
                    text_color = 'black'
                x_center = j + 0.5
                y_center = n - i - 0.5
                ax.text(x_center, y_center, wrapped_text,
                        ha='center', va='center',
                        fontsize=font_size,
                        color=text_color,
                        linespacing=1.5)
        plt.title("逻辑推理Bingo", fontsize=36)
        plt.tight_layout()
        plt.show()


if __name__ == "__main__":
    print('正在生成宾果游戏，请稍候...')
    bingo_gen = BingoGenerator(5)
    bingo_gen.plot_sentences_grid(color_mode=False)
    bingo_gen.plot_sentences_grid()
