"""The point before which no stored conversation is resumed (T-113, T-143).

A role result older than the latest of these events never continues its conversation:
skills a resume chose to go on without (``SkillsDropped``), and a decoy value seen in a run
(``HoneytokenTripped`` from the runner registry, ``ExecutionBlocked`` of that kind when the
event itself could not be written, ``ResumeSessionIgnored`` for a conversation the decoy
registry voided). Never the values themselves. Run by ``WorkflowRepository.void_version``.
"""

VOID_QUERY = (
    "SELECT MAX(version) AS v FROM events WHERE aggregate_id=? AND ("
    "kind IN ('SkillsDropped','HoneytokenTripped')"
    " OR (kind='ExecutionBlocked' AND json_extract(payload_json,'$.kind')='honeytoken')"
    " OR (kind='ResumeSessionIgnored' AND json_extract(payload_json,'$.reason')='honeytoken'))"
)
