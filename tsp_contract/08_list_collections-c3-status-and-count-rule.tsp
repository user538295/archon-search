// C3 — Counts and status, one rule (Use Cases; read by the list service and by the REST collection detail builder,
// so `GET /collections/{name}` cannot disagree with the list). Internal logical seam, public in
// archon_search/services/collections_service.py.
namespace CollectionStatusContract;

// What the folder sync records (progress.IndexingStatus). `indexed` is never persisted there.
enum RecordedStatus {
  pending,
  in_progress,
  done,
  failed,
}

enum CollectionStatus {
  pending,
  in_progress,
  done,
  failed,
  indexed,
  not_yet_indexed,
}

// The stored metadata row's fields the rule needs.
model StoredSignals {
  `namespace`: string;
  saved_chunk_count: int32;
  last_indexed: utcDateTime | null;
}

model CollectionCounts {
  // Live; 0 when not stored or when the count failed.
  doc_count: int32;

  // Live; 0 when not stored or when the count failed.
  chunk_count: int32;

  // Live chunk count > 0. Only when that count failed: saved_chunk_count > 0 or last_indexed set.
  // Never true for a collection that is not stored.
  has_content: boolean;
}

interface CollectionStatusRule {
  // `stored` is null for a collection with no metadata row in the caller's namespace (also a name that is invalid or
  // longer than 64 characters): no store call is made, and the detail's ACL counts are 0 too.
  // A count failure never propagates.
  counts(name: string, stored: StoredSignals | null): CollectionCounts;

  // Recorded progress wins; otherwise `indexed` when has_content, else `not_yet_indexed`.
  // A missing, corrupt or unreadable indexing state counts as no recorded progress.
  status(recorded: RecordedStatus | null, counts: CollectionCounts): CollectionStatus;
}
