from enum import Enum


class LineType(Enum):
    ROW = '行'
    COLUMN = '列'
    DIAGONAL = '对角线'


class PositionIndex(Enum):
    I = 0
    II = 1
    III = 2
    IV = 3
    V = 4
    SELF = '该格所在'


class DiagonalType(Enum):
    AUTO = '该格所在对角线'
    BOTH = '双对角线'
    MAIN = '主对角线'
    ANTI = '副对角线'
    NONE = ''


class ComparisonType(Enum):
    EQUAL = '等于'
    LESS_EQUAL = '小于等于'
    GREATER_EQUAL = '大于等于'
    LESS = '小于'
    GREATER = '大于'


class ExtremeType(Enum):
    MIN = '最少'
    MAX = '最多'


class SubMatrixType(Enum):
    ONES = '全1'
    ZEROS = '全0'
