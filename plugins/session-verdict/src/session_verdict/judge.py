"""Judge each final claim against the record and the re-runs, and each agent's report against its own record."""

from __future__ import annotations

from .claims import Claims
from .judge_after import (  # noqa: F401
    _After,
)
from .judge_between import (  # noqa: F401
    _Between,
)
from .judge_change import (  # noqa: F401
    _Change,
)
from .judge_clear import (  # noqa: F401
    _Clear,
)
from .judge_core import (
    _Judge,
)
from .judge_data import (  # noqa: F401
    _ADMITTED,
    _CANON,
    _ERREXIT,
    _ERREXIT_PLAIN,
    _EXCLUDING,
    _EXPANSION_ASSIGN,
    _FAILED,
    _FORMS,
    _GENERIC,
    _GRAMMAR,
    _GROUPS,
    _INSTALLS,
    _JOINERS,
    _KEYWORDS,
    _LEADING,
    _LOCAL_FILE,
    _NAME_PART,
    _NARROWING,
    _NEUTRAL,
    _NEVER_RAN,
    _NOHUP,
    _NON_RUNNERS,
    _NON_RUNNING,
    _NOT_RETRIED,
    _NOT_SOURCE,
    _NOT_SOURCE_STEMS,
    _PART_FAILED,
    _PASSED,
    _PASSED_THROUGH,
    _QUALIFIED,
    _RERUN_COUNT,
    _RERUN_DIFFERS,
    _RERUN_SKIPPED,
    _RETRIED,
    _SCOPE_RX,
    _SCOPES,
    _SCRIPT_LAUNCHERS,
    _SCRIPTS,
    _SET_LETTERS,
    _SET_NAMES,
    _SET_WORD,
    _SKIPPED,
    _SOURCE,
    _TEST_WORDS,
    _TESTS,
    _TESTS_CHANGED,
    _TOOL_LAUNCHERS,
    _TOOLS,
    _UNSAFE_DIRS,
    _UNSAFE_NAMES,
    _UNSAFE_VALUE,
    _WHOLE_FOLDERS,
    _WHOLE_ONLY,
    _WORST_FIRST,
    PART_OF_FAILED_RUN,
    RERUN_REASONS,
    _tokens,
)
from .judge_errexit import (  # noqa: F401
    _errexit,
    _errexit_change,
    _errexit_safe,
    _errexit_states,
    _neutral,
    _plain,
    _set_pipefail,
)
from .judge_exec import (  # noqa: F401
    _Exec,
)
from .judge_names import (  # noqa: F401
    _ambiguous,
    _bare,
    _folders,
    _holds,
    _identity,
    _named,
    _names_runner,
    _names_test,
    _narrowed,
    _narrower,
    _program,
    _reach,
    _unknown_option,
)
from .judge_picks import (  # noqa: F401
    _allowed,
    _config,
    _loose,
    _normal,
    _own_args,
    _picked,
    _picks,
    _positional,
    _runs_no_test,
    _selection,
    _selects,
)
from .judge_rerun import (  # noqa: F401
    _Rerun,
)
from .judge_scope import (  # noqa: F401
    _FILE,
    _GLOB,
    _component,
    _covers,
    _covers_admission,
    _qualifiers,
    _scope_words,
    _scoped,
    _step_scope,
    _variants,
    _whole,
)
from .judge_target import (  # noqa: F401
    _Claimed,
)
from .judge_text import (  # noqa: F401
    _counts,
    _env_step,
    _exports_all,
    _form,
    _listed_form,
    _odd_assignment,
    _passes,
    _said_by,
    _short_count,
    _shown_passes,
    _skipped_count,
    _unlisted_option,
)
from .judge_types import (  # noqa: F401
    Admitted,
    Judged,
    RepoView,
    _Part,
    _Run,
    _Target,
)
from .model import RerunResult, Timeline
from .setting import Setting


def judge(timeline: Timeline, claims: Claims, setting: Setting | None, reruns: tuple[RerunResult, ...],
          repo: RepoView) -> Judged:
    """Judge the final claims, check every readable agent's report, and find the last configured run."""
    return _Judge(timeline, setting, reruns, repo).run(claims)
