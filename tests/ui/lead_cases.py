"""What the headline must say for these votes. The script (flows.py) and the server (tests/test_pages.py) are held to the
same words, because a wrong headline shows a wrong result."""
CASES: list[tuple[list[int], str, list[str]]] = [
    ([4526914, 4318207, 5], "leads by 208.7K votes", ["4,526,914 votes", "4,318,207 votes"]),
    ([4526914, 4526913, 5], "leads by 1 vote", ["4,526,914 votes", "4,526,913 votes"]),
    ([1427, 1352], "leads by 75 votes", ["1,427 votes", "1,352 votes"]),
    ([45120, 23050], "leads by 22,070 votes", ["45,120 votes", "23,050 votes"]),
    ([999999, 5], "leads by 999.9K votes", ["999,999 votes", "5 votes"]),
    ([200005, 5], "leads by 200K votes", ["200,005 votes", "5 votes"]),
    ([1000005, 5], "leads by 1M votes", ["1,000,005 votes", "5 votes"]),
    ([20005, 5], "leads by 20,000 votes", ["20,005 votes", "5 votes"]),
    ([22055, 5], "leads by 22,050 votes", ["22,055 votes", "5 votes"]),
    ([700, 700, 5], "Achieng and Barasa have 700 votes each", []),
    ([700, 700, 700], "3 candidates have 700 votes each", []),
    ([700], "is the only candidate, with 700 votes", []),
    ([1], "is the only candidate, with 1 vote", []),
    ([0, 0], "No votes tallied yet.", []),
]
# With 900 and 700 votes: the headline, and what the two are called beside their votes.
NAMES: list[tuple[list[str], str, list[str]]] = [
    (["Sammy Douglas Kamau Waweru", "Samuel Muchina Nyagah"], "Sammy leads", ["Sammy Waweru", "Samuel Nyagah"]),
    (["Hon. Dr. Mary Wanjiru Otieno", "Eng Peter Ouma"], "Mary leads", ["Mary Otieno", "Peter Ouma"]),
    (["Sammy Kamau Waweru", "Peter Ouma", "SÁMMY Kigwa"], "Waweru leads", ["Sammy Waweru", "Peter Ouma"]),
    (["Kamau Waweru", "Peter Kamau"], "Waweru leads", ["Kamau Waweru", "Peter Kamau"]),
    (["Sammy Kamau Waweru", "Sammy Ouma", "Peter Waweru"], "Sammy Waweru leads", ["Sammy Waweru", "Sammy Ouma"]),
    (["Sammy Kamau Waweru", "Sammy Kigwa Waweru"], "Sammy Kamau Waweru leads", ["Sammy Kamau Waweru", "Sammy Kigwa Waweru"]),
    (["J. Kamau Waweru", "Peter Ouma"], "Waweru leads", ["J. Waweru", "Peter Ouma"]),
    (["Raila", "Peter Ouma"], "Raila leads", ["Raila", "Peter Ouma"]),
]
# Votes, everyone's votes, and the share that is said.
SHARES: list[tuple[int, int, str]] = [
    (0, 7, "0%"), (1, 1000, "0.1%"), (1, 1001, "under 0.1%"), (1, 28_000_000, "under 0.1%"), (33715, 39311, "85.8%"), (501, 1000, "50.1%"),
    (1, 8, "12.5%"), (1, 16, "6.3%"), (9994, 10000, "99.9%"), (9999, 10000, "99.9%"), (27_999_999, 28_000_000, "99.9%"), (5, 5, "100.0%"),
]
# Votes, with None for nobody wrote a number on any form: the headline, and the rows of the table.
BLANKS: list[tuple[list[int | None], str, list[str]]] = [
    ([120, None, None], "Achieng has 120 votes", ["Achieng 120", "Barasa No number on 4 forms –", "Chebet No number on 4 forms –"]),
    ([None, 0, 30], "Chebet leads by 30 votes", ["Chebet 30 100.0%", "Barasa 0 0%", "Achieng No number on 4 forms –"]),
    ([None, 50, 70], "Chebet leads by 20 votes", ["Chebet 70 58.3%", "Barasa 50 41.7%", "Achieng No number on 4 forms –"]),
]
