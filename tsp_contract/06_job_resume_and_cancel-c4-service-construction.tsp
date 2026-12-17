// C4 — Service construction and the job store (Interface Adapters <-> Use Cases wiring). Unchanged builders, new consumers.
// REST builds the service per request with build_jobs_service_from_state(request.app.state); MCP builds ONE service lazily in _shared_jobs_service() from create_app's job_store argument, shared by list_jobs, get_job, resume_job and cancel_job. server/app.py passes app.state.job_store to the MCP app at every mount path (the same object REST reads).
// The service holds only the store. The store primitive it relies on is unchanged: JobStore.transition(job_id, from_statuses, to_status, **fields) is an atomic compare-and-set that restores memory and re-raises when the write fails. No store, file-format or model change.
// Missing store on MCP: both new tools answer "job store not configured" with code internal_error, as get_job and export_collection do; they register regardless of other features.
namespace JobsServiceConstructionContract;

model JobStoreRef {
  // The one JobStore of the process.
  id: string;
}

model JobsServiceRef {
  store: JobStoreRef;
}

interface JobsServiceBuilders {
  // REST: per request, from app.state.job_store; raises when the state has no store.
  fromState(): JobsServiceRef;
  // MCP: lazily, once; returns nothing when the MCP app was built without a job store.
  fromStore(store: JobStoreRef): JobsServiceRef;
}

// The store primitive, as used by C1:
//   resume  : transition(job, {FAILED},            QUEUED)
//   cancel  : transition(job, {PENDING, RUNNING},  CANCELLING, cancel_requested = true, cancelled_before_start = (status was PENDING))
//             transition(job, {QUEUED},            CANCELLED,  cancel_requested = true)
// A write failure leaves the job in its old status; the service logs the cause and raises job_store_write_failed (C2).
