# Shared model service review and Pi qualification handoff

The application is a manually instantiated resource manager. Production launchers, root policy, broker and guardian are outside this change. The historical G2 report lacks console and Unix peer verification. The actual installed identities, available kernel enforcement, thermal condition and root approval remain unknown here.

## Isolated software review

From an existing Charlie repository, fetch the PR head into a new worktree and compare HEAD and its tree with the release receipt before executing candidate code. Use an owner-private scratch directory. The following development commands run the existing Executive and Agent Factory, exercise the alternate provider and inspect committed results. They do not contact Ollama.

    git fetch origin refs/heads/work/shared-model-manager
    git worktree add --detach ../charlie-msm-review FETCH_HEAD
    cd ../charlie-msm-review
    git log -1 --format='%H %T'
    trial=$(mktemp -d)
    python -B -m tools.discovery_collaborative --sandbox "$trial" --model-service fixture run first --question study-1
    python -B -m tools.discovery --journal "$trial/research.sqlite3" ask 'What has your research team been working on?'
    python -B -m tools.discovery --journal "$trial/research.sqlite3" model-ask --fixture 'Which source supports this result?'
    python -B -m tools.discovery --journal "$trial/research.sqlite3" model-status
    python -B -m tools.model_service_comparison "$trial/comparisons"
    python -B -m pytest -q tests/test_discovery_model_service.py tests/test_native_meditation.py

Omit --model-service for source-only research. The qwen selection without an active catalog slot records NOT_RUN and continues the source-first investigation. Each public comparison uses eight charged research work units. Both public cases produced the same citations, findings, checks, status and uncertainty in all three modes. No independent evidence-quality improvement was observed. Fixture time is desktop software time; native Qwen latency, RSS, throughput, thermal profile and cleanup are unmeasured for this candidate.

## Native review, separate from software acceptance

1. Compare the actual baseline, controller, model files, boot and protected controls to the existing approved inventory. Use the exact read-only preflight in docs/discovery/NATIVE_HANDOFF.md for the SSD, released archive and notebook. Preserve before hashes. Review the original Ollama manifest, every referenced weights/config blob, wrapper tag mapping and qualified binary against the independent recorded pins. An alias or matching model label cannot establish those identities.
2. In the foreground on Charlie, inspect broker readiness with python -B -m learning.native_meditation.client status. Record success or the specific socket, ownership, peer-credential, kernel or console refusal. Check fresh duty, cgroup limits, model identity, deadline, throttle, last cleanup and daily/cooldown receipts under the existing G2 procedure. A source checkout cannot supply these measurements.
3. The optional candidate flag is --shared-model-service. After independent G2 qualification and review of this candidate, the manual entry is python -B main.py --offline --native-meditation --shared-model-service. It obtains configuration through the existing broker, requires its nonempty pinned Discovery prompt catalog, and uses model-service beside the broker-selected research notebook. Default startup leaves this path disabled. Bind the exact candidate source, archive, catalog and notebook to the approved finite procedure. Dependencies are the current Pi Python environment, standard SQLite/flock, existing native broker/guardian, existing OperationalProvider, approved local Ollama binary, manifest and model blobs. No new daemon, listener, credential or model download is needed.
4. After G2 independently permits a supervised trial, exercise exactly one preapproved catalog question through the existing NativeMeditationCoordinator.window. Capture the protected slot ID, approved prompt hash, work/energy/resource measurements, durable answer event, provider unload and independent guardian finish. Exercise revocation and uncertain cleanup under separate authorized trials. Inspect queue expiry and client isolation. The owner/manual consultation remains separate. Ordinary specialist and owner prompts are ineligible for this live slot.
5. End the trial through the existing coordinator, verify guardian release on Charlie and compare launcher, service and protected state hashes with the original inventory. Close the isolated notebook and retain the entire trial directory and checksums. Removing the optional registration restores source-only behavior. Never delete an UNCERTAIN ledger to obtain another attempt.

## Future multi-request windows for separate review

Keep one-query slots for this release. A future protected policy would need to authenticate individual commissioned principals and approved templates, charge each subgrant to per-role and global budgets, persist replay fences before dispatch, and enforce an absolute external deadline. Independent native acceptance would need mixed-priority starvation, interrupted cleanup, revoked and replayed grants, thermal throttling, STOP latency, process death, power loss and proof that one client cannot read another's result. No multi-request window is implemented or authorized.
