"""Problem bank for the coding interview simulator.

Each problem has a statement for the candidate, notes for the interviewer
(clarifications, hints, follow-ups), hidden tests tagged by the edge case they
probe, a seeded input generator for the growth measurement and a reference
solution that computes every expected answer.
"""

import heapq
import random
from collections import defaultdict, deque

SUBLINEAR, LINEAR, QUADRATIC = 0, 1, 2
CLASS_NAMES = {
    SUBLINEAR: "O(1) or O(log n)",
    LINEAR: "O(n) or O(n log n)",
    QUADRATIC: "O(n^2)",
    3: "O(n^3) or worse",
}

DEFAULT_SIZES = [1000, 2000, 4000, 8000, 16000, 32000, 64000, 128000]


# ---------------------------------------------------------------- references

def ref_two_sum(nums, target):
    seen = {}
    for i, x in enumerate(nums):
        if target - x in seen:
            return [seen[target - x], i]
        seen[x] = i
    return []


def check_two_sum(args, got, expected):
    nums, target = args
    try:
        i, j = list(got)
        i, j = int(i), int(j)
    except (TypeError, ValueError):
        return False
    return i != j and 0 <= i < len(nums) and 0 <= j < len(nums) and nums[i] + nums[j] == target


def gen_two_sum(n, rng):
    # Every value is even except the last one, so the only pair with an odd sum
    # is the last two: a brute force has to scan every pair.
    evens = [2 * v for v in rng.sample(range(-10 * n, 10 * n), n - 1)]
    odd = 2 * rng.randrange(-10 * n, 10 * n) + 1
    return [evens + [odd], evens[-1] + odd]


def ref_valid_parentheses(s):
    pairs = {")": "(", "]": "[", "}": "{"}
    stack = []
    for ch in s:
        if ch in "([{":
            stack.append(ch)
        elif ch in pairs:
            if not stack or stack.pop() != pairs[ch]:
                return False
    return not stack


def gen_valid_parentheses(n, rng):
    out, stack = [], []
    opens = "([{"
    close = {"(": ")", "[": "]", "{": "}"}
    while len(out) + len(stack) < n:
        if stack and rng.random() < 0.45:
            out.append(close[stack.pop()])
        else:
            c = rng.choice(opens)
            stack.append(c)
            out.append(c)
    while stack:
        out.append(close[stack.pop()])
    return ["".join(out)]


def ref_merge_intervals(intervals):
    res = []
    for s, e in sorted(intervals):
        if res and s <= res[-1][1]:
            res[-1][1] = max(res[-1][1], e)
        else:
            res.append([s, e])
    return res


def gen_merge_intervals(n, rng):
    out = []
    for _ in range(n):
        s = rng.randrange(0, 20 * n)
        out.append([s, s + rng.randrange(0, 15)])
    return [out]


def ref_longest_unique_substring(s):
    last, left, best = {}, 0, 0
    for i, ch in enumerate(s):
        if ch in last and last[ch] >= left:
            left = last[ch] + 1
        last[ch] = i
        best = max(best, i - left + 1)
    return best


def gen_longest_unique_substring(n, rng):
    alphabet = [chr(c) for c in range(33, 127)]
    return ["".join(rng.choice(alphabet) for _ in range(n))]


def ref_group_anagrams(words):
    groups = defaultdict(list)
    for w in words:
        groups["".join(sorted(w))].append(w)
    return list(groups.values())


def check_groups(args, got, expected):
    try:
        norm = sorted(sorted(g) for g in got)
    except TypeError:
        return False
    return norm == sorted(sorted(g) for g in expected)


def gen_group_anagrams(n, rng):
    return [["".join(rng.choice("abcdefgh") for _ in range(5)) for _ in range(n)]]


def ref_product_except_self(nums):
    n = len(nums)
    out = [1] * n
    acc = 1
    for i in range(n):
        out[i] = acc
        acc *= nums[i]
    acc = 1
    for i in range(n - 1, -1, -1):
        out[i] *= acc
        acc *= nums[i]
    return out


def gen_product_except_self(n, rng):
    nums = [rng.choice((1, -1)) for _ in range(n)]
    nums[rng.randrange(n)] = 2
    return [nums]


def ref_num_islands(grid):
    if not grid:
        return 0
    rows, cols = len(grid), len(grid[0])
    seen = [[False] * cols for _ in range(rows)]
    count = 0
    for r in range(rows):
        for c in range(cols):
            if grid[r][c] == "1" and not seen[r][c]:
                count += 1
                seen[r][c] = True
                q = deque([(r, c)])
                while q:
                    x, y = q.popleft()
                    for nx, ny in ((x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)):
                        if 0 <= nx < rows and 0 <= ny < cols and grid[nx][ny] == "1" and not seen[nx][ny]:
                            seen[nx][ny] = True
                            q.append((nx, ny))
    return count


def gen_num_islands(n, rng):
    side = max(2, int(n ** 0.5))
    grid = [["1"] * side for _ in range(side)]
    for _ in range(side // 4):
        grid[rng.randrange(side)][rng.randrange(side)] = "0"
    return [grid]


def ref_search_rotated(nums, target):
    lo, hi = 0, len(nums) - 1
    while lo <= hi:
        mid = (lo + hi) // 2
        if nums[mid] == target:
            return mid
        if nums[lo] <= nums[mid]:
            if nums[lo] <= target < nums[mid]:
                hi = mid - 1
            else:
                lo = mid + 1
        else:
            if nums[mid] < target <= nums[hi]:
                lo = mid + 1
            else:
                hi = mid - 1
    return -1


def gen_search_rotated(n, rng):
    k = rng.randrange(n)
    base = list(range(0, 3 * n, 3))
    nums = base[k:] + base[:k]
    return [nums, nums[(k * 7 + n // 3) % n] if rng.random() < 0.8 else 1]


def ref_coin_change(coins, amount):
    inf = amount + 1
    dp = [0] + [inf] * amount
    for a in range(1, amount + 1):
        best = inf
        for c in coins:
            if c <= a and dp[a - c] + 1 < best:
                best = dp[a - c] + 1
        dp[a] = best
    return dp[amount] if dp[amount] <= amount else -1


def gen_coin_change(n, rng):
    return [[7, 23, 61, 97], n + rng.randrange(0, 7)]


def ref_course_schedule(num_courses, prerequisites):
    indeg = [0] * num_courses
    adj = [[] for _ in range(num_courses)]
    for a, b in prerequisites:
        adj[b].append(a)
        indeg[a] += 1
    q = deque(i for i in range(num_courses) if indeg[i] == 0)
    done = 0
    while q:
        x = q.popleft()
        done += 1
        for y in adj[x]:
            indeg[y] -= 1
            if indeg[y] == 0:
                q.append(y)
    return done == num_courses


def gen_course_schedule(n, rng):
    edges = [[i + 1, i] for i in range(n - 1)]
    for _ in range(n // 2):
        a = rng.randrange(1, n)
        edges.append([a, rng.randrange(0, a)])
    rng.shuffle(edges)
    return [n, edges]


def ref_min_meeting_rooms(intervals):
    heap = []
    for s, e in sorted(intervals):
        if heap and heap[0] <= s:
            heapq.heapreplace(heap, e)
        else:
            heapq.heappush(heap, e)
    return len(heap)


def gen_min_meeting_rooms(n, rng):
    out = []
    for _ in range(n):
        s = rng.randrange(0, 4 * n)
        out.append([s, s + rng.randrange(1, 40)])
    return [out]


def ref_trap_rain_water(height):
    left, right = 0, len(height) - 1
    lmax = rmax = water = 0
    while left < right:
        if height[left] < height[right]:
            lmax = max(lmax, height[left])
            water += lmax - height[left]
            left += 1
        else:
            rmax = max(rmax, height[right])
            water += rmax - height[right]
            right -= 1
    return water


def gen_trap_rain_water(n, rng):
    return [[rng.randrange(0, 1000) for _ in range(n)]]


# ---------------------------------------------------------------- the bank

def _t(args, tag, note=""):
    return {"args": args, "tag": tag, "note": note}


PROBLEMS = [
    {
        "id": "two-sum",
        "title": "Two Sum",
        "difficulty": "easy",
        "topics": ["arrays", "hashing"],
        "func": "two_sum",
        "signature": "def two_sum(nums: list[int], target: int) -> list[int]",
        "statement": "Return the indices of the two different positions in nums whose values add up to target. "
                     "Exactly one answer exists. The two indices may be returned in any order.",
        "constraints": "2 <= len(nums) <= 100000; values and target fit in 32-bit integers.",
        "examples": [[[2, 7, 11, 15], 9], [[3, 2, 4], 6]],
        "clarifications": [
            ["Can I use the same element twice?", "No, two different indices."],
            ["Can there be duplicates?", "Yes, values can repeat."],
            ["Is the array sorted?", "No."],
        ],
        "hints": [
            "For each number, what other value would you need to have seen already?",
            "A lookup from value to index makes that check O(1).",
            "Check the dictionary before inserting the current number, so x + x = target works only with two copies.",
        ],
        "follow_ups": ["What if the array were sorted? (two pointers, O(1) extra space)",
                       "Return all pairs instead of one."],
        "tests": [
            _t([[3, 3], 6], "duplicates", "both copies of the same value"),
            _t([[4, 1, 7, 3], 8], "no reuse", "4 + 4 would reuse index 0"),
            _t([[-1, -2, -3, -4, -5], -8], "negatives"),
            _t([[0, 4, 3, 0], 0], "zeros"),
            _t([[1, 5, 9, 14, 2, 8], 22], "answer at the end"),
            _t([[2147483647, -2147483648, 5, 1], -1], "large values"),
        ],
        "reference": ref_two_sum,
        "check": check_two_sum,
        "generator": gen_two_sum,
        "expected_class": LINEAR,
        "expected": "O(n) time, O(n) space",
    },
    {
        "id": "valid-parentheses",
        "title": "Valid Parentheses",
        "difficulty": "easy",
        "topics": ["strings", "stacks"],
        "func": "valid_parentheses",
        "signature": "def valid_parentheses(s: str) -> bool",
        "statement": "s contains only the characters ()[]{}. Return True when every bracket is closed by the "
                     "same type of bracket in the correct order.",
        "constraints": "0 <= len(s) <= 100000",
        "examples": [["()[]{}"], ["(]"], ["{[]}"]],
        "clarifications": [
            ["Is the empty string valid?", "Yes."],
            ["Can there be other characters?", "No, only the six bracket characters."],
        ],
        "hints": [
            "The most recently opened bracket must be closed first. Which data structure gives you that?",
            "Push opening brackets; on a closing bracket, check the top of the stack.",
            "Two more cases: a closing bracket with an empty stack, and brackets left open at the end.",
        ],
        "follow_ups": ["Return the index of the first error.", "Only one bracket type: can you use O(1) space?"],
        "tests": [
            _t([""], "empty"),
            _t(["("], "unclosed"),
            _t(["]"], "close on empty stack"),
            _t([")("], "wrong order"),
            _t(["([)]"], "interleaved"),
            _t(["((((((((((((((((((((((((((((((((((((((((()))))))))))))))))))))))))))))))))))))))))"], "deep nesting"),
            _t(["(("], "only openers"),
        ],
        "reference": ref_valid_parentheses,
        "generator": gen_valid_parentheses,
        "expected_class": LINEAR,
        "expected": "O(n) time, O(n) space",
    },
    {
        "id": "merge-intervals",
        "title": "Merge Intervals",
        "difficulty": "medium",
        "topics": ["arrays", "sorting", "intervals"],
        "func": "merge_intervals",
        "signature": "def merge_intervals(intervals: list[list[int]]) -> list[list[int]]",
        "statement": "Merge all overlapping intervals [start, end] and return the merged intervals sorted by start. "
                     "Intervals that touch (one ends where the next starts) count as overlapping.",
        "constraints": "0 <= len(intervals) <= 100000; start <= end.",
        "examples": [[[[1, 3], [2, 6], [8, 10], [15, 18]]]],
        "clarifications": [
            ["Is the input sorted?", "No."],
            ["Do [1,4] and [4,5] merge?", "Yes, touching intervals merge."],
            ["Can I modify the input?", "Yes."],
        ],
        "hints": [
            "If the intervals were sorted by start, which ones could overlap the current one?",
            "After sorting, only the last merged interval can overlap the next one.",
            "When merging, the new end is the max of both ends: one interval can contain the other.",
        ],
        "follow_ups": ["Insert one new interval into an already merged list.", "Intervals arrive as a stream."],
        "tests": [
            _t([[]], "empty"),
            _t([[[5, 7]]], "single"),
            _t([[[1, 4], [4, 5]]], "touching"),
            _t([[[1, 10], [2, 3], [4, 5]]], "contained"),
            _t([[[8, 10], [1, 3], [2, 6]]], "unsorted"),
            _t([[[1, 2], [1, 2], [1, 2]]], "duplicates"),
            _t([[[1, 4], [0, 0]]], "point interval"),
        ],
        "reference": ref_merge_intervals,
        "generator": gen_merge_intervals,
        "expected_class": LINEAR,
        "expected": "O(n log n) time for the sort",
    },
    {
        "id": "longest-unique-substring",
        "title": "Longest Substring Without Repeating Characters",
        "difficulty": "medium",
        "topics": ["strings", "sliding window", "hashing"],
        "func": "longest_unique_substring",
        "signature": "def longest_unique_substring(s: str) -> int",
        "statement": "Return the length of the longest substring of s in which no character repeats.",
        "constraints": "0 <= len(s) <= 100000; printable ASCII.",
        "examples": [["abcabcbb"], ["bbbbb"], ["pwwkew"]],
        "clarifications": [
            ["Substring or subsequence?", "Substring: contiguous."],
            ["Which characters?", "Any printable ASCII, including spaces."],
        ],
        "hints": [
            "Keep a window that never contains a repeat. When must the left edge move?",
            "Remember the last index of each character.",
            "The left edge only moves forward: take max(left, last[ch] + 1).",
        ],
        "follow_ups": ["At most k distinct characters instead of no repeats."],
        "tests": [
            _t([""], "empty"),
            _t([" "], "single space"),
            _t(["abba"], "left edge must not move back"),
            _t(["dvdf"], "repeat in the middle"),
            _t(["tmmzuxt"], "old repeat outside the window"),
            _t(["abcdefg"], "all unique"),
        ],
        "reference": ref_longest_unique_substring,
        "generator": gen_longest_unique_substring,
        "expected_class": LINEAR,
        "expected": "O(n) time, O(alphabet) space",
    },
    {
        "id": "group-anagrams",
        "title": "Group Anagrams",
        "difficulty": "medium",
        "topics": ["strings", "hashing"],
        "func": "group_anagrams",
        "signature": "def group_anagrams(words: list[str]) -> list[list[str]]",
        "statement": "Group the words that are anagrams of each other. Groups and words inside a group may be "
                     "in any order; repeated words stay in the output.",
        "constraints": "0 <= len(words) <= 100000; words are lowercase, length <= 20.",
        "examples": [[["eat", "tea", "tan", "ate", "nat", "bat"]]],
        "clarifications": [
            ["Does order matter?", "No."],
            ["Can a word be empty?", "Yes."],
        ],
        "hints": [
            "What do all anagrams of a word have in common?",
            "Use that as a dictionary key: the sorted letters, or a 26-count tuple.",
            "Comparing every pair of words is O(n^2); one pass with a key is O(n k log k).",
        ],
        "follow_ups": ["Words are very long: which key is cheaper, sorting or counting?"],
        "tests": [
            _t([[]], "empty"),
            _t([[""]], "empty word"),
            _t([["", ""]], "two empty words"),
            _t([["ab", "ba", "ab"]], "duplicates"),
            _t([["abc", "def"]], "no anagrams"),
            _t([["aab", "abb"]], "same letters, different counts"),
        ],
        "reference": ref_group_anagrams,
        "check": check_groups,
        "generator": gen_group_anagrams,
        "expected_class": LINEAR,
        "expected": "O(n k log k) time, k = word length",
    },
    {
        "id": "product-except-self",
        "title": "Product of Array Except Self",
        "difficulty": "medium",
        "topics": ["arrays", "prefix sums"],
        "func": "product_except_self",
        "signature": "def product_except_self(nums: list[int]) -> list[int]",
        "statement": "Return a list where position i holds the product of every element of nums except nums[i]. "
                     "Do it without division.",
        "constraints": "2 <= len(nums) <= 100000",
        "examples": [[[1, 2, 3, 4]], [[-1, 1, 0, -3, 3]]],
        "clarifications": [
            ["Can I use division?", "No."],
            ["Can there be zeros?", "Yes, any number of them."],
        ],
        "hints": [
            "The answer at i is (product of everything left of i) times (product of everything right of i).",
            "Compute the left products in one pass and the right products in a second pass.",
            "Keep the right product in one variable to use O(1) extra space besides the output.",
        ],
        "follow_ups": ["Do it with O(1) extra space besides the output."],
        "tests": [
            _t([[1, 2]], "two elements"),
            _t([[0, 4, 5]], "one zero"),
            _t([[0, 4, 0]], "two zeros"),
            _t([[-1, -2, -3]], "negatives"),
            _t([[5, 5, 5, 5]], "all equal"),
        ],
        "reference": ref_product_except_self,
        "generator": gen_product_except_self,
        "expected_class": LINEAR,
        "expected": "O(n) time, O(1) extra space",
    },
    {
        "id": "num-islands",
        "title": "Number of Islands",
        "difficulty": "medium",
        "topics": ["graphs", "bfs", "dfs", "grids"],
        "func": "num_islands",
        "signature": "def num_islands(grid: list[list[str]]) -> int",
        "statement": "grid is a map of '1' (land) and '0' (water). Count the islands: groups of land cells "
                     "connected horizontally or vertically (not diagonally).",
        "constraints": "0 <= rows, cols <= 400",
        "examples": [[[["1", "1", "0", "0"], ["1", "0", "0", "1"], ["0", "0", "1", "1"]]]],
        "clarifications": [
            ["Do diagonal cells connect?", "No."],
            ["Can I modify the grid?", "Yes."],
            ["Can the grid be empty?", "Yes, return 0."],
        ],
        "hints": [
            "Each time you find unvisited land, that is a new island. Then mark the whole island visited.",
            "Mark it with a BFS or DFS from that cell.",
            "A 400x400 island is 160,000 cells deep for a recursive DFS. Python's recursion limit is about 1,000.",
        ],
        "follow_ups": ["Count distinct island shapes.", "Land is added one cell at a time (union-find)."],
        "tests": [
            _t([[]], "empty grid"),
            _t([[["0"]]], "only water"),
            _t([[["1"]]], "single cell"),
            _t([[["1", "0"], ["0", "1"]]], "diagonal cells are separate"),
            _t([[["1", "0", "1", "0", "1"]]], "one row"),
            _t([[["1", "1", "1"], ["0", "0", "1"], ["1", "1", "1"]]], "snake shape"),
            _t([[["1"] * 40 for _ in range(40)]], "deep recursion", "40x40 land, 1,600 cells in one island"),
        ],
        "reference": ref_num_islands,
        "generator": gen_num_islands,
        "expected_class": LINEAR,
        "expected": "O(rows x cols) time",
        "size_word": "cells",
    },
    {
        "id": "search-rotated",
        "title": "Search in Rotated Sorted Array",
        "difficulty": "medium",
        "topics": ["binary search", "arrays"],
        "func": "search_rotated",
        "signature": "def search_rotated(nums: list[int], target: int) -> int",
        "statement": "nums was sorted ascending with distinct values, then rotated at an unknown pivot "
                     "(e.g. [0,1,2,4,5,6,7] became [4,5,6,7,0,1,2]). Return the index of target, or -1. "
                     "It must run in O(log n).",
        "constraints": "1 <= len(nums) <= 1000000; distinct values.",
        "examples": [[[4, 5, 6, 7, 0, 1, 2], 0], [[4, 5, 6, 7, 0, 1, 2], 3]],
        "clarifications": [
            ["Are values distinct?", "Yes."],
            ["Can it be not rotated at all?", "Yes."],
            ["Is a linear scan OK?", "No, O(log n) is required."],
        ],
        "hints": [
            "Split at mid: at least one half is always sorted.",
            "Compare nums[lo] with nums[mid] to find the sorted half, then check if target is inside it.",
            "Use <= when comparing nums[lo] and nums[mid], or a two-element array breaks.",
        ],
        "follow_ups": ["What changes if values can repeat?"],
        "tests": [
            _t([[1], 0], "single, missing"),
            _t([[1], 1], "single, present"),
            _t([[1, 3], 3], "two elements"),
            _t([[3, 1], 1], "two elements, rotated"),
            _t([[1, 2, 3, 4, 5], 4], "not rotated"),
            _t([[5, 1, 2, 3, 4], 5], "target at the pivot"),
            _t([[6, 7, 1, 2, 3, 4, 5], 8], "missing, above all"),
        ],
        "reference": ref_search_rotated,
        "generator": gen_search_rotated,
        "expected_class": SUBLINEAR,
        "expected": "O(log n) time",
        "sizes": [4096, 16384, 65536, 262144, 1048576],
        "no_copy": True,
    },
    {
        "id": "min-meeting-rooms",
        "title": "Meeting Rooms Needed",
        "difficulty": "medium",
        "topics": ["intervals", "heaps", "sorting", "scheduling"],
        "func": "min_meeting_rooms",
        "signature": "def min_meeting_rooms(intervals: list[list[int]]) -> int",
        "statement": "Each interval [start, end) is a meeting. Return the minimum number of rooms so no two "
                     "meetings share a room at the same time. A meeting ending at 10 frees its room for one "
                     "starting at 10.",
        "constraints": "0 <= len(intervals) <= 100000",
        "examples": [[[[0, 30], [5, 10], [15, 20]]], [[[7, 10], [2, 4]]]],
        "clarifications": [
            ["Does a meeting ending at 10 conflict with one starting at 10?", "No."],
            ["Is the input sorted?", "No."],
        ],
        "hints": [
            "Sort by start time. When a meeting starts, which room could it reuse?",
            "The room that frees up earliest: keep the end times in a min-heap.",
            "Alternative: sort starts and ends separately and sweep with two pointers.",
        ],
        "follow_ups": ["Return which room each meeting gets."],
        "tests": [
            _t([[]], "empty"),
            _t([[[1, 5], [5, 10]]], "back to back"),
            _t([[[1, 5], [1, 5], [1, 5]]], "identical"),
            _t([[[1, 10], [2, 3], [4, 5]]], "nested"),
            _t([[[9, 10], [4, 9], [4, 17]]], "unsorted"),
        ],
        "reference": ref_min_meeting_rooms,
        "generator": gen_min_meeting_rooms,
        "expected_class": LINEAR,
        "expected": "O(n log n) time",
    },
    {
        "id": "course-schedule",
        "title": "Course Schedule",
        "difficulty": "medium",
        "topics": ["graphs", "topological sort", "dependencies"],
        "func": "course_schedule",
        "signature": "def course_schedule(num_courses: int, prerequisites: list[list[int]]) -> bool",
        "statement": "Courses are numbered 0 to num_courses - 1. A pair [a, b] means b must be taken before a. "
                     "Return True when all courses can be finished.",
        "constraints": "1 <= num_courses <= 100000; 0 <= len(prerequisites) <= 200000",
        "examples": [[2, [[1, 0]]], [2, [[1, 0], [0, 1]]]],
        "clarifications": [
            ["Can a course require itself?", "Yes, that makes it impossible."],
            ["Can the same pair repeat?", "Yes."],
        ],
        "hints": [
            "This is a directed graph. When is it impossible to finish?",
            "Detect a cycle: Kahn's algorithm (in-degrees and a queue) or DFS with three colours.",
            "A chain of 100,000 courses breaks a recursive DFS in Python; Kahn's algorithm has no recursion.",
        ],
        "follow_ups": ["Return a valid order (topological sort)."],
        "tests": [
            _t([1, []], "no prerequisites"),
            _t([1, [[0, 0]]], "self loop"),
            _t([3, [[1, 0], [1, 0], [2, 1]]], "duplicate pair"),
            _t([4, [[1, 0], [3, 2], [2, 3]]], "cycle in a second component"),
            _t([3, [[0, 1], [0, 2], [1, 2]]], "diamond, no cycle"),
            _t([3000, [[i + 1, i] for i in range(2999)]], "deep recursion", "a chain of 3,000 courses"),
        ],
        "reference": ref_course_schedule,
        "generator": gen_course_schedule,
        "expected_class": LINEAR,
        "expected": "O(V + E) time",
        "size_word": "courses",
    },
    {
        "id": "coin-change",
        "title": "Coin Change",
        "difficulty": "medium",
        "topics": ["dynamic programming"],
        "func": "coin_change",
        "signature": "def coin_change(coins: list[int], amount: int) -> int",
        "statement": "Return the fewest coins that add up to amount, using unlimited coins of each value, "
                     "or -1 when it cannot be done.",
        "constraints": "1 <= len(coins) <= 12; 0 <= amount <= 100000",
        "examples": [[[1, 2, 5], 11], [[2], 3]],
        "clarifications": [
            ["Unlimited coins of each kind?", "Yes."],
            ["amount = 0?", "Return 0."],
        ],
        "hints": [
            "Does taking the largest coin first always work? Try coins [1, 3, 4] and amount 6.",
            "Let best[a] be the fewest coins for amount a. How does it relate to best[a - coin]?",
            "Fill best[] bottom-up from 0; a memoised recursion hits Python's recursion limit for large amounts.",
        ],
        "follow_ups": ["Count the number of ways instead of the fewest coins."],
        "tests": [
            _t([[1], 0], "amount zero"),
            _t([[3, 5], 7], "impossible"),
            _t([[1, 3, 4], 6], "greedy fails"),
            _t([[186, 419, 83, 408], 6249], "larger amount"),
            _t([[5, 10], 1], "smaller than every coin"),
            _t([[1, 2], 3000], "deep recursion", "amount 3,000"),
        ],
        "reference": ref_coin_change,
        "generator": gen_coin_change,
        "expected_class": LINEAR,
        "expected": "O(amount x coins) time",
        "size_word": "amount",
    },
    {
        "id": "trap-rain-water",
        "title": "Trapping Rain Water",
        "difficulty": "hard",
        "topics": ["arrays", "two pointers", "stacks"],
        "func": "trap_rain_water",
        "signature": "def trap_rain_water(height: list[int]) -> int",
        "statement": "height[i] is the height of a bar of width 1. Return how many units of rain water are "
                     "trapped between the bars.",
        "constraints": "0 <= len(height) <= 100000; 0 <= height[i] <= 100000",
        "examples": [[[0, 1, 0, 2, 1, 0, 1, 3, 2, 1, 2, 1]], [[4, 2, 0, 3, 2, 5]]],
        "clarifications": [
            ["Can the list be empty?", "Yes, return 0."],
            ["Does water spill off the edges?", "Yes."],
        ],
        "hints": [
            "Water above bar i = min(highest bar to its left, highest bar to its right) - height[i].",
            "Precompute left maxima and right maxima in two passes: O(n).",
            "Two pointers: move the side with the lower max, because that side decides the water level.",
        ],
        "follow_ups": ["The 2D version (a height map): which data structure?"],
        "tests": [
            _t([[]], "empty"),
            _t([[5]], "single bar"),
            _t([[1, 2, 3, 4]], "only rising"),
            _t([[4, 3, 2, 1]], "only falling"),
            _t([[2, 0, 2]], "one pit"),
            _t([[3, 0, 0, 2, 0, 4]], "wide pit"),
            _t([[0, 0, 0]], "flat"),
        ],
        "reference": ref_trap_rain_water,
        "generator": gen_trap_rain_water,
        "expected_class": LINEAR,
        "expected": "O(n) time, O(1) space",
    },
]

BY_ID = {p["id"]: p for p in PROBLEMS}


def get(problem_id):
    return BY_ID.get(problem_id)


def sizes_for(problem):
    return problem.get("sizes", DEFAULT_SIZES)


def make_input(problem, n, seed=7):
    return problem["generator"](n, random.Random(seed * 1000003 + n))


def is_correct(problem, args, got, expected):
    check = problem.get("check")
    if check:
        return bool(check(args, got, expected))
    if isinstance(expected, bool) and not isinstance(got, bool):
        return False
    return _norm(got) == _norm(expected)


def _norm(value):
    if isinstance(value, (list, tuple)):
        return [_norm(v) for v in value]
    return value
