# Check our results yourself

You do not have to trust OurTally. This small program downloads a published set of results and checks it on your own
computer. It is separate from the code that runs our website. OurTally is independent and its results are not official.

## What you need

- Python 3.9 or newer. Macs and Linux computers often have it. For Windows, get it from <https://www.python.org/downloads/>.
- This folder, with all five `.py` files in it. Nothing else has to be installed.
- About 3 GB of free disk space for the whole country. It takes a few minutes, and a line shows how far it is.
- The address of the results of one election. It ends in `/results/` and the name of the election.

## Check a set of results

Open a terminal (on Windows: Command Prompt) in the folder where you saved them, and type:

```
python3 verify.py ADDRESS
```

On Windows, type `py` in place of `python3`. A folder on your computer works in place of the address.

The last line gives the answer:

- **everything checked is consistent**: all checks passed.
- **PROBLEM(S) FOUND**: each problem is listed above that line. Please tell us, and tell others.
- **COULD NOT CHECK**: the address is wrong, the internet is down, or the set is unfinished.

## What it checks

1. **No file was changed or lost.** Every file has a fingerprint (SHA-256) in a list called the manifest.
2. **Every total is right.** It adds up all the station rows again and compares the answers with the published totals.
3. **Only the right forms are tallied.** Each station is tallied once for each seat, only when its votes are settled. A
   form with more votes than registered voters is tallied only after a reviewer has approved its numbers.
4. **Blank is not zero.** A box with nothing in it must never have become a 0.
5. **The change log is unbroken.** Each row carries the fingerprint of the row before it. A set holds the rows added since
   the set before it, which the manifest names under `previous`.

6. **The numbers are the ones in the change log.** Every number in a station row must be the last one that the log says was
   accepted. The program reads the logs of the earlier sets too. In a copy of one set those are not there, so it says how
   many numbers it could not compare.

## Keep a copy, and compare

Copies kept by many people make it hard for anyone, including us, to change the past unseen. To keep one:

```
python3 verify.py ADDRESS --save my-copy
```

To compare it with someone else's copy, or with what is online under the same address later:

```
python3 verify.py my-copy --compare THEIR-COPY
```

Results change as forms arrive, so both must be copies of the same set. To name one set, add its folder name to the
address: `ADDRESS/20270810T183000.000000Z`. You can also just compare the "Fingerprint of this set" that the program
prints: if two people see the same fingerprint, they have the same set.

## What it cannot tell you

- **Whether a number was read correctly from the paper.** Every station row has the address of its form. Open some and look.
- **Whether a form from the election commission is genuine.**
- **Numbers still being checked.** They are not published, only marked `being_checked`. Rows of the change log that hold
  such a number come without their text, so only their place in the log can be checked. Once the number is final, our
  website shows the whole row at `/audit`, with the random `salt` that was in it, and anyone can check its fingerprint.
