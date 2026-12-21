# fixture: tests assert exact line numbers


def top(x):
    return x + 1


class Outer:
    """doc"""

    class Inner:
        def m(self):
            return 1

    @staticmethod
    def decorated():
        return 2

    def meth(self):
        def helper():
            return 3
        return helper()


VALUE = top(2)
