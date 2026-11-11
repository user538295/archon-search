// C4 — How JobsService is built and which JobStore it reads (Interface Adapters <-> Use Cases wiring).
// services/container.py gains build_jobs_service(job_store) beside the route and explain builders, and build_jobs_service_from_state(state) for REST, which reads state.job_store per request (the existing pattern).
// MCP builds the service lazily on the first call from the job_store argument of its create_app. That argument is the same object REST reads: server/app.py passes job_store=app.state.job_store into the MCP app, and app.state.job_store is the store handed to create_app.
// The service holds no config, pipeline or embedder: only the store. JobsService.list and JobsService.get are plain synchronous methods (the store reads are synchronous and nothing awaits; C1).
namespace JobsServiceConstructionContract;

model JobStoreHandle {
  // JobStore.get(job_id) -> job or null, and JobStore.list() -> a copy of all jobs. Both synchronous reads; the service never writes.
  readOps: string[];
}

// MCP create_app receives job_store as optional. With no store both tools answer McpErrorResponse(error="job store not configured", code="internal_error"), the answer export_collection and import_collection already give (JOB_STORE_NOT_CONFIGURED_DETAIL, INTERNAL_ERROR_CODE). The tools are registered whether or not the store, a key store or any other feature is configured.
model MissingStoreAnswer {
  error: "job store not configured";
  code: "internal_error";
}
