// C7 — CLI `archon-search collection list` (Presentation <-> REST over HTTP, C5).
import "./08_list_collections-c2-collection-entry.tsp";

namespace ListCollectionsCliContract;

model Options {
  api_url?: string;
  api_key?: string;
  json?: boolean = false;
}

// `--json`: stdout is the REST body (the C2 array), indent 2, sorted keys, nothing else.
model JsonOutput {
  body: CollectionEntryContract.CollectionEntry[];
}

// Text mode, one row per entry in server order, fields separated by two spaces:
//   <name>  docs=<doc_count>  chunks=<chunk_count>  status=<status>
// and, when searchable is false, additionally:  not searchable  path=<path>
// Every server string is printed with non-printable characters replaced. No entries: "No collections found.".
// After the rows, when any entry has doc_count 0, the existing hint, extended to say: check the folder path,
// run `archon-search sync`, then `archon-search jobs list` and the server log.
model TextOutput {
  rows: string[];
  hint?: string;
}

// Exit 0 on success. Exit 1 with a message on stderr for a connect or transport failure, a non-200 answer
// (401, 503) or a body that is not an array of objects.
interface CollectionList {
  list(options: Options): JsonOutput | TextOutput;
}
