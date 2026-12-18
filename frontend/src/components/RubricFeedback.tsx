import React from "react";
import { AlertTriangle, Quote } from "lucide-react";
import { InterviewEvaluationResult } from "../types";

const BAND_LABEL: Record<string, string> = {
  strong: "Strong",
  solid: "Solid",
  developing: "Developing",
  weak: "Needs work",
};

function warningText(code: string): string | null {
  const [key, value] = code.split(":");
  switch (key) {
    case "insufficient_evidence":
      return "Not enough in the answer to score it. Nothing was invented.";
    case "instruction_like_text_ignored":
      return "The answer contained instructions to the evaluator. They were ignored.";
    case "unverified_evidence_dropped":
      return `${value} quote(s) the AI gave were not in your answer and were discarded.`;
    case "unverified_claims_dropped":
      return `${value} suggested error(s) did not quote your answer and were discarded.`;
    case "dimensions_not_assessed":
      return `${value} rubric area(s) could not be assessed.`;
    case "score_capped":
    case "unknown_dimensions_ignored":
      return null; // shown on the dimension itself, or not useful to the candidate
    default:
      return code;
  }
}

const STATUS_NOTE: Record<string, string> = {
  capped_no_evidence: "capped: no supporting quote",
  capped_incorrect_claim: "capped: incorrect statement",
  not_assessed: "not assessed",
};

export const RubricFeedback: React.FC<{ result: InterviewEvaluationResult }> = ({ result }) => {
  const max = result.max_dimension_score ?? 4;
  const warnings = (result.warnings ?? []).map(warningText).filter((w): w is string => !!w);
  return (
    <div className="rubric-feedback">
      <div className="rubric-summary">
        {result.assessable && result.overall_score != null ? (
          <>
            <span className={`rubric-score band-${result.band ?? "none"}`}>
              {result.overall_score}
              <small>/100</small>
            </span>
            <span className="rubric-band">{BAND_LABEL[result.band ?? ""] ?? ""}</span>
          </>
        ) : (
          <span className="rubric-band">Not scored</span>
        )}
        <span className="text-muted rubric-meta">
          {result.rubric_title ?? result.rubric_id} · confidence {result.confidence ?? "low"}
        </span>
      </div>

      {warnings.map((w) => (
        <div key={w} className="rubric-warning">
          <AlertTriangle size={14} /> {w}
        </div>
      ))}

      {result.assessable && result.dimension_scores && (
        <table className="rubric-table">
          <tbody>
            {result.dimension_scores.map((d) => (
              <tr key={d.dimension}>
                <th scope="row">
                  {d.label}
                  <div className="text-muted rubric-weight">weight {Math.round(d.weight * 100)}%</div>
                </th>
                <td className="rubric-dim-score">
                  {d.score == null ? "–" : `${d.score}/${max}`}
                  {STATUS_NOTE[d.status] && <div className="rubric-cap">{STATUS_NOTE[d.status]}</div>}
                </td>
                <td>
                  {d.rationale && <div>{d.rationale}</div>}
                  {d.evidence.map((q, i) => (
                    <div key={i} className="rubric-evidence">
                      <Quote size={12} /> “{q}”
                    </div>
                  ))}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}

      {result.incorrect_claims && result.incorrect_claims.length > 0 && (
        <div>
          <div className="form-label">Statements to correct</div>
          <ul className="interview-list">
            {result.incorrect_claims.map((c, i) => (
              <li key={i}>
                <span className={`badge-subtle severity-${c.severity}`}>{c.severity}</span> “{c.quote}”: {c.issue}
              </li>
            ))}
          </ul>
        </div>
      )}

      <div className="rubric-columns">
        {result.strengths && result.strengths.length > 0 && (
          <div>
            <div className="form-label">Strengths</div>
            <ul className="interview-list">
              {result.strengths.map((s, i) => (
                <li key={i}>{s}</li>
              ))}
            </ul>
          </div>
        )}
        {result.weaknesses && result.weaknesses.length > 0 && (
          <div>
            <div className="form-label">To improve</div>
            <ul className="interview-list">
              {result.weaknesses.map((s, i) => (
                <li key={i}>{s}</li>
              ))}
            </ul>
          </div>
        )}
      </div>

      {result.missing_concepts && result.missing_concepts.length > 0 && (
        <div>
          <div className="form-label">Concepts not covered</div>
          <div className="rubric-chips">
            {result.missing_concepts.map((m) => (
              <span key={m} className="badge-subtle">{m}</span>
            ))}
          </div>
        </div>
      )}

      {result.deduction_rationale && (
        <p className="interview-notice">
          <strong>{result.assessable ? "Why points were lost: " : "Why: "}</strong>
          {result.deduction_rationale}
        </p>
      )}

      {result.improved_answer_example && (
        <details className="rubric-example">
          <summary>See an example answer</summary>
          <p className="text-muted interview-notice">{result.improved_answer_label}</p>
          <p>{result.improved_answer_example}</p>
        </details>
      )}

      {result.structure_hints && (
        <details className="rubric-example">
          <summary>Structure hints</summary>
          <p className="text-muted interview-notice">{result.structure_hints.label}</p>
          <p>
            {result.structure_hints.word_count} words · {result.structure_hints.conciseness}
            {result.structure_hints.star &&
              ` · STAR: ${(["situation", "task", "action", "result"] as const)
                .map((k) => `${k} ${result.structure_hints!.star![k] ? "✓" : "–"}`)
                .join(", ")}`}
          </p>
        </details>
      )}

      {result.notice && <p className="text-muted interview-notice">{result.notice}</p>}
    </div>
  );
};
