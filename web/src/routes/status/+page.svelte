<script lang="ts">
	import { api, unwrap } from '#lib/api/client.js';
	import type {
		Coverage,
		CusipStatus,
		Failure,
		FailureDetail,
		Job,
		JobRequest,
		PriceStatus,
		Run,
		SourceStatus,
		Status
	} from '#lib/api/types.js';
	import * as Table from '#lib/components/ui/table/index.js';
	import {
		FLAG_LABELS,
		FORM13F_FLAG_LABELS,
		PRICE_FLAG_LABELS,
		ago,
		dateTime,
		day,
		duration,
		integer,
		money,
		percent
	} from '#lib/format.js';

	const TASKS: Record<string, string> = {
		'carney.sec.insider_hourly': 'Insider: latest filings',
		'carney.sec.insider_nightly': 'Insider: catch up',
		'carney.sec.insider_backfill': 'Insider: backfill',
		'carney.sec.insider_bootstrap': 'Insider: last 30 days',
		'carney.sec.insider_reparse': 'Insider: parse again',
		'carney.sec.insider_retry': 'Insider: retry failures',
		'carney.sec.form13f_hourly': '13F: latest filings',
		'carney.sec.form13f_nightly': '13F: catch up',
		'carney.sec.form13f_backfill': '13F: backfill',
		'carney.sec.form13f_bootstrap': '13F: last two quarters',
		'carney.sec.form13f_reparse': '13F: parse again',
		'carney.sec.form13f_retry': '13F: retry failures',
		'carney.sec.form13f_rebuild': '13F: rebuild changes',
		'carney.cusips.map': '13F: map CUSIPs',
		'carney.sec.schedule13_hourly': '13D/G: latest filings',
		'carney.sec.schedule13_nightly': '13D/G: catch up',
		'carney.sec.schedule13_backfill': '13D/G: backfill',
		'carney.sec.schedule13_bootstrap': '13D/G: last 90 days',
		'carney.sec.schedule13_reparse': '13D/G: parse again',
		'carney.sec.schedule13_retry': '13D/G: retry failures',
		'carney.sec.form144_hourly': '144: latest notices',
		'carney.sec.form144_nightly': '144: catch up',
		'carney.sec.form144_backfill': '144: backfill',
		'carney.sec.form144_bootstrap': '144: last 90 days',
		'carney.sec.form144_reparse': '144: parse again',
		'carney.sec.form144_retry': '144: retry failures',
		'carney.congress.members': 'Congress: members',
		'carney.congress.house_daily': 'House: latest reports',
		'carney.congress.house_backfill': 'House: backfill',
		'carney.congress.house_bootstrap': 'House: this year',
		'carney.congress.house_reparse': 'House: parse again',
		'carney.congress.house_retry': 'House: retry failures',
		'carney.congress.senate_daily': 'Senate: latest reports',
		'carney.congress.senate_backfill': 'Senate: backfill',
		'carney.congress.senate_bootstrap': 'Senate: this year',
		'carney.congress.senate_reparse': 'Senate: parse again',
		'carney.congress.senate_retry': 'Senate: retry failures',
		'carney.prices.update': 'Prices: update',
		'carney.retry_stalled_jobs': 'Requeue stalled jobs',
		'carney.prune_jobs': 'Prune old jobs'
	};
	const COUNTS: Record<string, string> = {
		filings: 'Filings',
		transactions: 'Transactions',
		holdings: 'Holdings',
		issuers: 'Companies',
		insiders: 'Insiders',
		managers: 'Managers',
		quarters: 'Quarters',
		quarters_to_rebuild: 'Quarters to rebuild',
		parsed: 'Reports read',
		unparsed: 'Unparsed (scans)',
		failed: 'Failed to read',
		late: 'Reported late',
		manual_rows: 'Rows entered by hand',
		members: 'Members',
		unmatched_filers: 'Unmatched filers',
		assets_to_review: 'Assets to review',
		documents_to_enter: 'Scans without rows',
		electronic_parsed_permille: 'Electronic reports read',
		schedule_13d: '13D (active)',
		schedule_13g: '13G (passive)',
		read_from_xml: 'Read from XML',
		read_from_text: 'Read from text (legacy)',
		high_confidence: 'Numbers sure',
		low_confidence: 'Numbers partly read',
		no_numbers: 'Numbers not read',
		holders: 'Holders',
		companies: 'Companies',
		chains: 'Holder–company histories',
		sale_reported: 'Sale reported on Form 4',
		partly_reported: 'Sale partly reported',
		no_sale_yet: 'No sale reported yet',
		no_sale_in_window: 'No sale in the 3-month window',
		sellers: 'Sellers'
	};
	/** Counts given in thousandths, shown as a percentage. */
	const PERMILLE = new Set(['electronic_parsed_permille']);
	const CONGRESS_FLAG_LABELS: Record<string, string> = {
		trade_after_filing: 'Trade dated after the report was filed',
		notified_before_trade: 'Notified before the trade date'
	};
	const SOURCE_FLAG_LABELS: Record<string, Record<string, string>> = {
		'sec-insider': FLAG_LABELS,
		'sec-13f': FORM13F_FLAG_LABELS,
		'congress-house': CONGRESS_FLAG_LABELS,
		'congress-senate': CONGRESS_FLAG_LABELS
	};
	const PRICE_COUNTS: Record<string, { label: string; title: string }> = {
		securities: {
			label: 'Securities',
			title: 'Listed share classes, delisted companies, benchmarks'
		},
		listed: { label: 'Listed now', title: 'In SEC’s list of current tickers: updated nightly' },
		with_prices: { label: 'With prices', title: 'Securities with a price history' },
		no_data: {
			label: 'No price history',
			title: 'No provider has prices (mostly delisted companies); backtests report these'
		},
		failing: { label: 'Failing', title: 'The latest attempt failed; retried on the next run' },
		mismatched: {
			label: 'Disagree with filings',
			title:
				'Most open-market prices in filings fall outside the day’s range: probably another security'
		}
	};
	const RUN_SOURCES: Record<string, string> = {
		'sec-insider': 'Insider',
		'sec-13f': '13F',
		'sec-13dg': '13D/G',
		'sec-144': '144',
		'congress-house': 'House',
		'congress-senate': 'Senate',
		'congress-members': 'Members',
		cusips: 'CUSIPs',
		prices: 'Prices'
	};
	/** Filing sources jobs can be queued for, by the prefix of their job names. */
	const JOB_SOURCES = {
		insider: 'insider filings (Forms 3, 4, 5)',
		form13f: '13F holdings',
		schedule13: '5% holders (13D and 13G)',
		form144: 'proposed sales (Form 144)',
		house: 'House trade reports (PTRs)',
		senate: 'Senate trade reports (PTRs)'
	} as const;
	type JobSource = keyof typeof JOB_SOURCES;
	const WORKER_STALE_MS = 60_000;
	const CUSIP_STATUS: Record<string, string> = {
		mapped: 'With a ticker',
		unlisted: 'Unlisted',
		not_found: 'Not found',
		invalid: 'Invalid CUSIP',
		pending: 'Not looked up yet'
	};

	let status = $state<Status | null>(null);
	let runs = $state<Run[]>([]);
	let olderRuns = $state<number | null>(null);
	let failures = $state<Failure[]>([]);
	let moreFailures = $state(false);
	let jobs = $state<Job[]>([]);
	let error = $state('');
	let message = $state('');
	let selected = $state<number[]>([]);
	let details = $state<Record<number, FailureDetail>>({});
	let backfill = $state({ since: '', until: '', force: false });
	let jobSource = $state<JobSource>('insider');
	const congressJobs = $derived(jobSource === 'house' || jobSource === 'senate');
	let now = $state(Date.now());

	async function refresh() {
		try {
			const [s, r, f, j] = await Promise.all([
				api.GET('/api/status').then(unwrap),
				api.GET('/api/runs', { params: { query: { limit: 20 } } }).then(unwrap),
				api.GET('/api/failures', { params: { query: { limit: 100 } } }).then(unwrap),
				api.GET('/api/jobs', { params: { query: { limit: 20 } } }).then(unwrap)
			]);
			status = s;
			runs = r.items;
			olderRuns = r.next_before_id;
			failures = f.items;
			moreFailures = f.next_before_id !== null;
			jobs = j;
			selected = selected.filter((id) => f.items.some((x) => x.id === id));
			error = '';
		} catch (e) {
			error = e instanceof Error ? e.message : String(e);
		}
		now = Date.now();
	}

	async function loadOlderRuns() {
		if (olderRuns === null) return;
		const page = unwrap(
			await api.GET('/api/runs', { params: { query: { limit: 20, before_id: olderRuns } } })
		);
		runs = [...runs, ...page.items];
		olderRuns = page.next_before_id;
	}

	const busy = $derived(
		(status?.sources.some((s) => s.running.length > 0) ?? false) ||
			(status?.prices.running.length ?? 0) > 0 ||
			(status?.cusips.running.length ?? 0) > 0 ||
			jobs.some((j) => j.status === 'todo' || j.status === 'doing')
	);

	$effect(() => {
		void refresh();
	});

	// Refresh while something is running or queued.
	$effect(() => {
		if (!busy) return;
		const timer = setInterval(() => void refresh(), 5000);
		return () => clearInterval(timer);
	});

	async function queue(body: JobRequest, label: string) {
		message = '';
		const result = await api.POST('/api/jobs', { body });
		if (result.response.status === 409) message = `${label}: already queued.`;
		else if (result.data)
			message =
				result.data.job_ids.length > 1
					? `${label}: queued as jobs ${result.data.job_ids.join(', ')}.`
					: `${label}: queued as job ${result.data.job_id}.`;
		else message = `${label}: could not queue (${result.response.status}).`;
		await refresh();
	}

	/** A job of the selected filing source: ``insider-latest``, ``form13f-latest``, … */
	function sourceJob(kind: string, args: Record<string, unknown> = {}): JobRequest {
		return { job: `${jobSource}-${kind}`, ...args } as JobRequest;
	}

	async function cancelJob(job: Job) {
		await api.POST('/api/jobs/{job_id}/cancel', { params: { path: { job_id: job.id } } });
		await refresh();
	}

	async function cancelRun(run: Run) {
		await api.POST('/api/runs/{run_id}/cancel', { params: { path: { run_id: run.id } } });
		await refresh();
	}

	async function toggleDetail(failure: Failure) {
		if (details[failure.id]) {
			const rest = { ...details };
			delete rest[failure.id];
			details = rest;
			return;
		}
		const found = unwrap(
			await api.GET('/api/failures/{failure_id}', {
				params: { path: { failure_id: failure.id } }
			})
		);
		details = { ...details, [failure.id]: found };
	}

	function workerState(s: Status): { ok: boolean; text: string } {
		const latest = s.workers[0];
		if (!latest) return { ok: false, text: 'No worker has registered.' };
		const age = now - new Date(latest.last_heartbeat).getTime();
		if (age > WORKER_STALE_MS)
			return { ok: false, text: `No worker heartbeat since ${ago(latest.last_heartbeat, now)}.` };
		return {
			ok: true,
			text: `Worker running (heartbeat ${ago(latest.last_heartbeat, now)}${s.workers.length > 1 ? `, ${s.workers.length} registered` : ''}).`
		};
	}

	function lowerFirst(text: string): string {
		return text.charAt(0).toLowerCase() + text.slice(1);
	}

	function statsText(stats: Run['stats']): string {
		return Object.entries(stats)
			.filter(([key]) => key !== 'stage')
			.map(
				([key, value]) =>
					`${key.replaceAll('_', ' ')} ${typeof value === 'number' ? integer(value) : String(value)}`
			)
			.join(' · ');
	}

	const RUN_TONE: Record<string, string> = {
		running: 'text-foreground',
		cancelling: 'text-estimate',
		succeeded: 'text-buy',
		failed: 'text-sell',
		cancelled: 'text-muted-foreground'
	};
	const JOB_TONE: Record<string, string> = {
		todo: 'text-foreground',
		doing: 'text-foreground',
		succeeded: 'text-buy',
		failed: 'text-sell',
		aborted: 'text-muted-foreground',
		cancelled: 'text-muted-foreground'
	};

	const button =
		'rounded-md border px-3 py-1.5 text-sm hover:bg-muted disabled:pointer-events-none disabled:opacity-50';
	const control =
		'h-8 rounded-md border bg-background px-2 text-sm outline-none focus-visible:ring-2 focus-visible:ring-ring/50';

	function coverageText(c: Coverage): string {
		const parts = [`history from ${day(c.start_date)}`];
		if (c.datasets_through) parts.push(`SEC data sets loaded through ${day(c.datasets_through)}`);
		if (c.per_filing_from) parts.push(`filing by filing from ${day(c.per_filing_from)}`);
		return parts.join(' · ');
	}
</script>

<svelte:head><title>Status · carney</title></svelte:head>

{#snippet source(s: SourceStatus)}
	<section class="space-y-4 rounded-lg border p-4">
		<div class="flex flex-wrap items-baseline justify-between gap-2">
			<h2 class="text-lg font-semibold">
				{s.label}
				{#if s.source.startsWith('congress-')}
					<a href="/status/congress" class="ml-2 text-sm font-normal underline">Review</a>
				{/if}
			</h2>
			<p class="text-sm">
				Data through
				<span class="tabular font-semibold">{day(s.latest_public_date)}</span>
				· last successful run
				<span title={dateTime(s.last_success?.finished_at)}>
					{ago(s.last_success?.finished_at, now)}
				</span>
				{#if s.last_run && s.last_run.status === 'failed'}
					· <span class="text-sell">the latest run failed</span>
				{/if}
			</p>
		</div>
		{#if s.notice}
			<p class="rounded-md border border-estimate/40 p-2 text-sm" role="status">{s.notice}</p>
		{/if}
		<p class="text-xs text-muted-foreground">{coverageText(s.coverage)}</p>
		<dl class="grid grid-cols-2 gap-3 text-sm sm:grid-cols-5">
			{#each Object.entries(s.counts) as [key, value] (key)}
				<div>
					<dt class="text-xs text-muted-foreground">{COUNTS[key] ?? key}</dt>
					<dd class="tabular text-base font-semibold">
						{PERMILLE.has(key) ? percent(value / 1000) : integer(value)}
					</dd>
				</div>
			{/each}
		</dl>
		<div class="grid gap-4 text-sm md:grid-cols-3">
			<div>
				<h3 class="text-xs font-medium text-muted-foreground">Unresolved failures</h3>
				{#if Object.keys(s.errors).length}
					<p>
						{Object.entries(s.errors)
							.map(([stage, n]) => `${integer(n)} ${stage}`)
							.join(' · ')}
					</p>
				{:else}
					<p class="text-buy">None</p>
				{/if}
			</div>
			<div>
				<h3 class="text-xs font-medium text-muted-foreground">Per-filing queue</h3>
				<p>
					{Object.entries(s.queue)
						.map(([state, n]) => `${integer(n)} ${state}`)
						.join(' · ') || 'Empty'}
				</p>
			</div>
			<div>
				<h3 class="text-xs font-medium text-muted-foreground">
					Data-quality flags (NF-R3){s.source === 'sec-13f' ? ', by filing' : ''}
				</h3>
				{#if Object.keys(s.flags).length}
					<ul>
						{#each Object.entries(s.flags) as [flag, n] (flag)}
							{@const label = SOURCE_FLAG_LABELS[s.source]?.[flag] ?? flag}
							<li title={flag}>{integer(n)} × {lowerFirst(label)}</li>
						{/each}
					</ul>
				{:else}
					<p class="text-buy">None</p>
				{/if}
			</div>
		</div>
	</section>
{/snippet}

{#snippet prices(p: PriceStatus)}
	<section class="space-y-4 rounded-lg border p-4">
		<div class="flex flex-wrap items-baseline justify-between gap-2">
			<h2 class="text-lg font-semibold">Daily prices</h2>
			<p class="text-sm">
				Prices through
				<span class="tabular font-semibold">{day(p.latest_date)}</span>
				· last successful run
				<span title={dateTime(p.last_success?.finished_at)}>
					{ago(p.last_success?.finished_at, now)}
				</span>
				{#if p.last_run && p.last_run.status === 'failed'}
					· <span class="text-sell">the latest run failed</span>
				{/if}
			</p>
		</div>
		<p class="text-xs text-muted-foreground">
			Providers:
			{Object.entries(p.providers)
				.map(([name, n]) => `${name} ${integer(n)}`)
				.join(' · ') || 'none yet'}. Prices are stored as traded, with splits and dividends.
		</p>
		<dl class="grid grid-cols-2 gap-3 text-sm sm:grid-cols-6">
			{#each Object.entries(p.counts) as [key, value] (key)}
				<div title={PRICE_COUNTS[key]?.title}>
					<dt class="text-xs text-muted-foreground">{PRICE_COUNTS[key]?.label ?? key}</dt>
					<dd
						class="tabular text-base font-semibold {(key === 'failing' || key === 'mismatched') &&
						value > 0
							? 'text-estimate'
							: ''}"
					>
						{integer(value)}
					</dd>
				</div>
			{/each}
		</dl>
		<div class="grid gap-4 text-sm md:grid-cols-2">
			<div>
				<h3 class="text-xs font-medium text-muted-foreground">Suspicious bars (PX-3)</h3>
				{#if Object.keys(p.flags).length}
					<ul>
						{#each Object.entries(p.flags) as [flag, n] (flag)}
							<li>{integer(n)} × {lowerFirst(PRICE_FLAG_LABELS[flag] ?? flag)}</li>
						{/each}
					</ul>
				{:else}
					<p class="text-buy">None</p>
				{/if}
			</div>
			<div>
				<h3 class="text-xs font-medium text-muted-foreground">
					Filing prices against market prices (NF-R3)
				</h3>
				<p>
					{integer(p.trades_checked)} open-market trades checked against the day’s range;
					<span class={p.trades_off ? 'text-estimate' : ''}>
						{integer(p.trades_off)} outside it
					</span>.
				</p>
			</div>
		</div>
	</section>
{/snippet}

{#snippet cusipCard(c: CusipStatus)}
	{@const cov = c.coverage}
	<section class="space-y-4 rounded-lg border p-4">
		<div class="flex flex-wrap items-baseline justify-between gap-2">
			<h2 class="text-lg font-semibold">
				CUSIP mapping (13F)
				<a href="/status/cusips" class="ml-2 text-sm font-normal underline">Review mappings</a>
			</h2>
			<p class="text-sm">
				Last successful run
				<span title={dateTime(c.last_success?.finished_at)}>
					{ago(c.last_success?.finished_at, now)}
				</span>
				{#if c.last_run && c.last_run.status === 'failed'}
					· <span class="text-sell">the latest run failed</span>
				{/if}
			</p>
		</div>
		{#if cov && cov.value > 0}
			<p class="text-sm" title="Measured at the end of the last mapping run ({dateTime(cov.at)})">
				Quarter ended {day(cov.quarter)} (period of report):
				<span
					class="tabular font-semibold {cov.mapped / cov.value >= 0.95
						? 'text-buy'
						: 'text-estimate'}"
				>
					{percent(cov.mapped / cov.value)}
				</span>
				of {money(cov.value)} in long positions has a ticker (target 95%);
				<span class="tabular">{percent(cov.linked / cov.value)}</span> is linked to a company with prices.
			</p>
		{:else}
			<p class="text-sm text-muted-foreground">
				No complete quarter mapped yet: 13F reports are due 45 days after the quarter.
			</p>
		{/if}
		<dl class="grid grid-cols-2 gap-3 text-sm sm:grid-cols-7">
			{#each ['mapped', 'unlisted', 'not_found', 'invalid', 'pending'] as key (key)}
				<div>
					<dt class="text-xs text-muted-foreground">{CUSIP_STATUS[key]}</dt>
					<dd class="tabular text-base font-semibold">{integer(c.counts[key] ?? 0)}</dd>
				</div>
			{/each}
			<div title="Matched by name, or a ticker whose company could not be confirmed">
				<dt class="text-xs text-muted-foreground">Low confidence</dt>
				<dd class="tabular text-base font-semibold">{integer(c.low_confidence)}</dd>
			</div>
			<div>
				<dt class="text-xs text-muted-foreground">Overrides</dt>
				<dd class="tabular text-base font-semibold">{integer(c.overrides)}</dd>
			</div>
		</dl>
		<p class="text-xs text-muted-foreground">
			{#if c.openfigi_key}
				OpenFIGI with an API key: about 25,000 CUSIPs a minute.
			{:else}
				OpenFIGI without an API key: about 250 CUSIPs a minute, most valuable first; a free key (<code>
					openfigi.api_key
				</code>) is 100 times faster.
			{/if}
			Unlisted means a bond, a foreign-only or a delisted security.
		</p>
	</section>
{/snippet}

<div class="space-y-8">
	<div class="flex flex-wrap items-baseline justify-between gap-2">
		<h1 class="text-2xl font-semibold tracking-tight">Status</h1>
		<button type="button" class="text-sm underline" onclick={() => void refresh()}>Refresh</button>
	</div>

	{#if error}<p class="text-sm text-destructive" role="alert">Could not load: {error}</p>{/if}

	{#if status}
		{@const worker = workerState(status)}
		<p class="text-sm {worker.ok ? 'text-muted-foreground' : 'text-sell'}">
			{worker.text}
			{#if !worker.ok}
				Queued jobs wait until one starts (<code>docker compose up -d worker</code> or
				<code>carney worker</code>).
			{/if}
		</p>

		{#each status.sources as s (s.source)}
			{@render source(s)}
		{/each}
		{@render prices(status.prices)}
		{@render cusipCard(status.cusips)}

		<section class="space-y-3">
			<h2 class="text-lg font-semibold">Run a job</h2>
			<label class="flex items-center gap-2 text-sm">
				<span class="text-muted-foreground">Filing jobs for</span>
				<select class={control} bind:value={jobSource}>
					{#each Object.entries(JOB_SOURCES) as [value, label] (value)}
						<option {value}>{label}</option>
					{/each}
				</select>
			</label>
			<div class="flex flex-wrap gap-2">
				<button
					type="button"
					class={button}
					onclick={() => queue(sourceJob('latest'), 'Latest filings')}
					title={jobSource === 'house'
						? "Read this year's House index and load new reports (the daily job)"
						: jobSource === 'senate'
							? 'Search the Senate eFD since the last search and load new reports (the daily job)'
							: "Read EDGAR's latest-filings feed and load new filings (the hourly job)"}
				>
					{congressJobs ? 'Fetch latest reports' : 'Fetch latest filings'}
				</button>
				{#if congressJobs}
					<button
						type="button"
						class={button}
						onclick={() => queue({ job: 'congress-members' }, 'Members')}
						title="Load members of Congress, their terms and committees (the daily job does this weekly)"
					>
						Load members
					</button>
				{:else}
					<button
						type="button"
						class={button}
						onclick={() => queue(sourceJob('catch-up'), 'Catch up')}
						title="Read the daily indexes since the last pass and load anything missing (the nightly job)"
					>
						Catch up from daily indexes
					</button>
				{/if}
				<button
					type="button"
					class={button}
					onclick={() =>
						queue(sourceJob('reparse', { failed: true, outdated: false }), 'Parse again')}
					title="Parse failed documents again from the archive, without downloading"
				>
					Parse failed documents again
				</button>
				<button
					type="button"
					class={button}
					onclick={() =>
						queue(sourceJob('reparse', { failed: false, outdated: true }), 'Parse again')}
					title="Parse filings read by an older parser version again, from the archive"
				>
					Parse outdated filings again
				</button>
				<button
					type="button"
					class={button}
					onclick={() => queue({ job: 'prices-update', full: false }, 'Prices')}
					title="Fetch daily prices for every security that is due (the nightly job)"
				>
					Update prices
				</button>
				<button
					type="button"
					class={button}
					onclick={() => queue({ job: 'cusips-map', retry_not_found: false }, 'Map CUSIPs')}
					title="Map 13F CUSIPs to tickers, most valuable first (the 13F jobs do this after loading)"
				>
					Map CUSIPs
				</button>
				<button
					type="button"
					class={button}
					onclick={() => queue({ job: 'form13f-rebuild', everything: false }, 'Rebuild 13F')}
					title="Rebuild 13F quarter-over-quarter changes for the quarters whose filings, units, mappings or splits changed (the 13F jobs do this after loading)"
				>
					Rebuild 13F changes
				</button>
			</div>
			<form
				class="flex flex-wrap items-center gap-2 text-sm"
				onsubmit={(e) => {
					e.preventDefault();
					void queue(
						sourceJob('backfill', {
							since: backfill.since || null,
							until: backfill.until || null,
							force: backfill.force
						}),
						'Backfill'
					);
				}}
			>
				<span class="text-muted-foreground">Backfill {JOB_SOURCES[jobSource]}</span>
				<label class="flex items-center gap-1">
					from <input type="date" class={control} bind:value={backfill.since} />
				</label>
				<label class="flex items-center gap-1">
					to <input type="date" class={control} bind:value={backfill.until} />
				</label>
				{#if jobSource === 'insider' || jobSource === 'form13f'}
					<label class="flex items-center gap-1.5" title="Reload data sets already loaded">
						<input type="checkbox" bind:checked={backfill.force} /> reload loaded data sets
					</label>
				{/if}
				<button type="submit" class={button}>Queue backfill</button>
				{#if jobSource === 'schedule13'}
					<span class="basis-full text-xs text-muted-foreground">
						No bulk data set exists for 13D and 13G: the backfill fetches each filing, about 25,000
						a year, so years of history take hours.
					</span>
				{/if}
				{#if jobSource === 'form144'}
					<span class="basis-full text-xs text-muted-foreground">
						Form 144 has been filed electronically only since April 2023; the backfill fetches each
						notice, about 30,000 a year, so it takes hours.
					</span>
				{/if}
			</form>
			{#if message}<p class="text-sm" role="status">{message}</p>{/if}
		</section>

		<section class="space-y-3">
			<h2 class="text-lg font-semibold">Jobs</h2>
			<Table.Root>
				<Table.Header>
					<Table.Row>
						<Table.Head>Job</Table.Head>
						<Table.Head>Status</Table.Head>
						<Table.Head>Queued</Table.Head>
						<Table.Head>Took</Table.Head>
						<Table.Head>Run</Table.Head>
						<Table.Head></Table.Head>
					</Table.Row>
				</Table.Header>
				<Table.Body>
					{#each jobs as job (job.id)}
						<Table.Row>
							<Table.Cell title="{job.task_name} #{job.id}">
								{TASKS[job.task_name] ?? job.task_name}
							</Table.Cell>
							<Table.Cell class={JOB_TONE[job.status] ?? ''}>
								{job.status === 'doing' ? 'running' : job.status === 'todo' ? 'queued' : job.status}
								{#if job.abort_requested && job.status === 'doing'}(stopping){/if}
							</Table.Cell>
							<Table.Cell title={dateTime(job.queued_at)}>{ago(job.queued_at, now)}</Table.Cell>
							<Table.Cell class="tabular">
								{job.started_at ? duration(job.started_at, job.finished_at) : '—'}
							</Table.Cell>
							<Table.Cell>{job.run_id ? `#${job.run_id}` : '—'}</Table.Cell>
							<Table.Cell class="text-right">
								{#if (job.status === 'todo' || job.status === 'doing') && !job.abort_requested}
									<button type="button" class="text-xs underline" onclick={() => cancelJob(job)}>
										{job.status === 'todo' ? 'Cancel' : 'Stop'}
									</button>
								{/if}
							</Table.Cell>
						</Table.Row>
					{:else}
						<Table.Row>
							<Table.Cell colspan={6} class="text-muted-foreground">No jobs yet.</Table.Cell>
						</Table.Row>
					{/each}
				</Table.Body>
			</Table.Root>
		</section>

		<section class="space-y-3">
			<h2 class="text-lg font-semibold">Ingestion runs</h2>
			<Table.Root>
				<Table.Header>
					<Table.Row>
						<Table.Head>#</Table.Head>
						<Table.Head>Kind</Table.Head>
						<Table.Head>Status</Table.Head>
						<Table.Head>Started</Table.Head>
						<Table.Head>Took</Table.Head>
						<Table.Head>Counters</Table.Head>
						<Table.Head></Table.Head>
					</Table.Row>
				</Table.Header>
				<Table.Body>
					{#each runs as run (run.id)}
						<Table.Row>
							<Table.Cell class="tabular">{run.id}</Table.Cell>
							<Table.Cell title="{run.source}, triggered by {run.triggered_by}">
								<span class="text-muted-foreground">{RUN_SOURCES[run.source] ?? run.source}</span>
								{run.kind}
							</Table.Cell>
							<Table.Cell class={RUN_TONE[run.status] ?? ''} title={run.error ?? ''}>
								{run.status}{#if run.status === 'running' && run.stats.stage}: {run.stats
										.stage}{/if}
							</Table.Cell>
							<Table.Cell title={dateTime(run.started_at)}>{ago(run.started_at, now)}</Table.Cell>
							<Table.Cell class="tabular">{duration(run.started_at, run.finished_at)}</Table.Cell>
							<Table.Cell
								class="max-w-96 truncate text-xs"
								title={run.error ?? statsText(run.stats)}
							>
								{#if run.error}<span class="text-sell">{run.error}</span>{:else}{statsText(
										run.stats
									)}{/if}
							</Table.Cell>
							<Table.Cell class="text-right">
								{#if run.status === 'running'}
									<button type="button" class="text-xs underline" onclick={() => cancelRun(run)}>
										Stop
									</button>
								{/if}
							</Table.Cell>
						</Table.Row>
					{:else}
						<Table.Row>
							<Table.Cell colspan={7} class="text-muted-foreground">No runs yet.</Table.Cell>
						</Table.Row>
					{/each}
				</Table.Body>
			</Table.Root>
			{#if olderRuns !== null}
				<button type="button" class="text-sm underline" onclick={loadOlderRuns}>Older runs</button>
			{/if}
		</section>

		<section class="space-y-3">
			<div class="flex flex-wrap items-baseline gap-3">
				<h2 class="text-lg font-semibold">Failed documents</h2>
				<span class="text-sm text-muted-foreground">
					Fetch failures are fetched again; parse and load failures are parsed again from the
					archive.
				</span>
			</div>
			{#if failures.length}
				<div class="flex gap-2">
					<button
						type="button"
						class={button}
						disabled={!selected.length}
						onclick={() =>
							queue({ job: 'retry', failure_ids: selected }, `Retry ${selected.length}`)}
					>
						Retry selected ({selected.length})
					</button>
					<button
						type="button"
						class={button}
						onclick={() => queue({ job: 'retry', failure_ids: null }, 'Retry all')}
					>
						Retry all
					</button>
				</div>
			{/if}
			<Table.Root>
				<Table.Header>
					<Table.Row>
						<Table.Head><span class="sr-only">Select</span></Table.Head>
						<Table.Head>Document</Table.Head>
						<Table.Head>Stage</Table.Head>
						<Table.Head>Error</Table.Head>
						<Table.Head class="text-right">Attempts</Table.Head>
						<Table.Head>Last seen</Table.Head>
					</Table.Row>
				</Table.Header>
				<Table.Body>
					{#each failures as failure (failure.id)}
						<Table.Row>
							<Table.Cell>
								<input
									type="checkbox"
									aria-label="Select {failure.document_key}"
									checked={selected.includes(failure.id)}
									onchange={(e) =>
										(selected = e.currentTarget.checked
											? [...selected, failure.id]
											: selected.filter((id) => id !== failure.id))}
								/>
							</Table.Cell>
							<Table.Cell class="tabular">
								<span class="text-muted-foreground" title={failure.source}>
									{RUN_SOURCES[failure.source] ?? failure.source}
								</span>
								{#if failure.url}
									<a
										href={failure.url}
										target="_blank"
										rel="noopener noreferrer"
										class="hover:underline"
									>
										{failure.document_key} ↗
									</a>
								{:else}
									{failure.document_key}
								{/if}
							</Table.Cell>
							<Table.Cell>{failure.stage}{failure.archived ? '' : ' (not archived)'}</Table.Cell>
							<Table.Cell class="max-w-md whitespace-normal">
								<button
									type="button"
									class="text-left hover:underline"
									onclick={() => toggleDetail(failure)}
									aria-expanded={Boolean(details[failure.id])}
								>
									<span class="font-medium">{failure.error_type}</span>: {failure.message}
								</button>
								{#if details[failure.id]}
									<pre
										class="mt-2 max-h-64 overflow-auto rounded bg-muted p-2 text-xs whitespace-pre">{details[
											failure.id
										].detail ?? 'No traceback recorded.'}</pre>
								{/if}
							</Table.Cell>
							<Table.Cell class="tabular text-right">{failure.attempts}</Table.Cell>
							<Table.Cell title={dateTime(failure.last_seen_at)}>
								{ago(failure.last_seen_at, now)}
							</Table.Cell>
						</Table.Row>
					{:else}
						<Table.Row>
							<Table.Cell colspan={6} class="text-muted-foreground">
								No unresolved failures.
							</Table.Cell>
						</Table.Row>
					{/each}
				</Table.Body>
			</Table.Root>
			{#if moreFailures}
				<p class="text-xs text-muted-foreground">Showing the latest 100 failures.</p>
			{/if}
		</section>
	{:else if !error}
		<p class="text-sm text-muted-foreground">Loading…</p>
	{/if}
</div>
