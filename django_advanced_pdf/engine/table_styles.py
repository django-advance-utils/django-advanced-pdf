class TableStyleCommands(list):
    """
    A table's style commands, in the order they were read, able to give those that can reach a row without going
    through them all. A cell whose text holds tags reads the commands that reach it, and most commands are for one row,
    so going through them all for each such cell took time in proportion to the square of the table's length.

    Commands may only be added to the end, which is all the index allows for: once a row has been read, any other change
    to the list can make for_row give the wrong commands, or fail.
    """

    def __init__(self, commands=()):
        super().__init__(commands)
        self._indexed = 0
        # The positions of the commands for one row, by row, and of the rest.
        self._one_row = {}
        self._other_rows = []

    def for_row(self, row):
        """The commands that may reach this row, in order: all those for this row alone, and all those that are not
        for one row alone, whether or not they reach it."""
        for position in range(self._indexed, len(self)):
            start, end = self[position][1:3]
            if start[1] == end[1]:
                self._one_row.setdefault(start[1], []).append(position)
            else:
                self._other_rows.append(position)
        self._indexed = len(self)
        return [self[position] for position in sorted(self._other_rows + self._one_row.get(row, []))]
