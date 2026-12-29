"""Output and error precedence at the optimized parser boundaries."""

from array import array

import pytest

from dochan.cfb import CFBError, CFBResourceError, ENDOFCHAIN, OleFileIO
from dochan.model.equation import Equation
from test_cfb import compound


@pytest.mark.parametrize('cycle', [False, True])
def test_cfb_chain_preserves_error_order_and_rolls_back_claims(cycle):
    raw, _ = compound()
    with OleFileIO(raw) as ole:
        # Sector 4 is an unopened stream sector and 1 is the container's FAT.
        before = ole._owners[:]
        table = array('I', [ENDOFCHAIN] * len(before))
        table[4] = 4 if cycle else 1
        error = CFBError if cycle else CFBResourceError
        message = ('duplicate sector allocation or cyclic chain' if cycle
                   else 'chain length limit exceeded')
        with pytest.raises(error, match=message):
            ole._chain(4, table, 42, limit=1)
        assert ole._owners == before


def test_hwp_equation_word_boundaries_and_substitution_order():
    script = r' alpha-alpha Alpha alpha한 alpha_2 \alpha sqrt {sin x} x over y <= z '
    assert Equation(script=script).latex == (
        r'\alpha-\alpha \Alpha alpha한 alpha_2 \\alpha \sqrt{\sin x} \frac{x}{y} \leq  z'
    )
