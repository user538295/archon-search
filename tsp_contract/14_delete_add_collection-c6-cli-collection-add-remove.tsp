// C6 — `archon-search collection add <path>` and `collection remove <name>` (Presentation <-> REST). HTTP clients of C4.
import "./06_job_resume_and_cancel-c8-shared-job-render.tsp";

namespace CollectionAddRemoveCliContract;

model AddInvocation {
  // Sent as typed.
  path: string;

  // --model, new. Sent as `embedding_model` only when given.
  `model`?: string;

  // --wait, as today.
  wait?: boolean;

  // --json, new. The job as REST answers it is the only stdout: the 202 body; with --wait the finished job (the 202 body
  // if polling stops early), progress lines on stderr.
  json?: boolean;

  api_url?: string;
  api_key?: string;
}

model RemoveInvocation {
  // Sent as ONE encoded URL path segment (`_collection_segment`): empty or holding "/" is refused without a request.
  name: string;

  // --json, new. The REST body is the only stdout.
  json?: boolean;

  api_url?: string;
  api_key?: string;
}

model DeleteResponse {
  name: string;
  deleted: boolean;
}

// Text mode keeps today's lines: the submitted-job line, "Track progress with: archon-search jobs show <id>", and
// "Removed collection '<name>'."; with --wait also "Collection '<name>' ingested successfully." after a DONE job. Server
// values are cleaned of control characters.
model Success {
  exit_code: 0;
  stdout: string | SharedJobRenderContract.JobResponse | DeleteResponse;
}

// Every refusal prints `Error: <server detail>` (with Retry-After) on stderr, one line, no traceback; a connect failure
// keeps today's message. With --wait a job that does not end DONE exits 1 (with --json its body is still printed).
model Failure {
  exit_code: 1;
  stderr: string;
}

interface CollectionCli {
  add(invocation: AddInvocation): Success | Failure;
  remove(invocation: RemoveInvocation): Success | Failure;
}
