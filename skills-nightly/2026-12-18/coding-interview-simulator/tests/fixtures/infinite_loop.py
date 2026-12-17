def valid_parentheses(s):
    stack = []
    i = 0
    while i < len(s):
        ch = s[i]
        if ch in "([{":
            stack.append(ch)
            i += 1
        elif stack and {")": "(", "]": "[", "}": "{"}[ch] == stack[-1]:
            stack.pop()
            i += 1
        elif not stack:
            continue
        else:
            return False
    return not stack
