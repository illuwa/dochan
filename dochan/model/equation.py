"""Equation model — 수식"""
import re
from dataclasses import dataclass, field


_GREEK_WORD = re.compile(
    r'\b(?:alpha|beta|gamma|delta|epsilon|zeta|eta|theta|iota|kappa|lambda|mu|nu|xi|'
    r'pi|rho|sigma|tau|upsilon|phi|chi|psi|omega|'
    r'Alpha|Beta|Gamma|Delta|Epsilon|Zeta|Eta|Theta|Iota|Kappa|Lambda|Mu|Nu|Xi|'
    r'Pi|Rho|Sigma|Tau|Upsilon|Phi|Chi|Psi|Omega)\b'
)
_FUNCTION_WORD = re.compile(r'\b(?:sum|int|prod|lim|sin|cos|tan|log|ln|exp)\b')
_SQRT_BRACED = re.compile(r'sqrt\s*\{([^}]*)\}')
_SQRT_WORD = re.compile(r'sqrt\s+(\w+)')
_FRACTION = re.compile(r'(\{[^}]+\}|\w+)\s+over\s+(\{[^}]+\}|\w+)')
_OPERATORS = (
    (' times ', r' \times '),
    (' pm ', r' \pm '),
    (' inf ', r' \infty '),
    ('<=', r'\leq '),
    ('>=', r'\geq '),
    ('!=', r'\neq '),
    (' cdot ', r' \cdot '),
    (' approx ', r' \approx '),
)


@dataclass
class Equation:
    """수식 — HWP(EQEDIT 스크립트) 또는 타 포맷(사전 변환 LaTeX)"""
    script: str = ""
    # OMML 등 비-HWP 소스가 직접 변환한 LaTeX. 설정되면 script 변환 대신 사용.
    latex_override: str = ""
    # Explicit source syntax when supplied by a reader; empty preserves legacy output.
    script_format: str = ""
    # HWPX <hp:ctrl> 경로의 글자처럼 취급 여부(리더 내부 전달용, 출력·비교에 쓰지 않음).
    _treat_as_char: bool = field(default=False, repr=False, compare=False)

    @property
    def latex(self) -> str:
        """HWP 수식 스크립트 → LaTeX 변환 (override 우선)"""
        if self.latex_override:
            return self.latex_override
        if not self.script:
            return ""
        return _hwp_to_latex(self.script)


def _hwp_to_latex(script: str) -> str:
    """Basic HWP equation → LaTeX conversion"""
    text = _GREEK_WORD.sub(r'\\\g<0>', script.strip())
    for old, new in _OPERATORS:
        text = text.replace(old, new)

    text = _FUNCTION_WORD.sub(r'\\\g<0>', text)
    text = _SQRT_BRACED.sub(r'\\sqrt{\1}', text)
    text = _SQRT_WORD.sub(r'\\sqrt{\1}', text)
    return _FRACTION.sub(r'\\frac{\1}{\2}', text)
