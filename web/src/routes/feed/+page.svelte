<script lang="ts">
	import { goto } from '$app/navigation';
	import { page } from '$app/state';
	import type { FeedQuery, FeedSort, Role, SortOrder } from '#lib/api/types.js';
	import EventReturns from '#lib/components/EventReturns.svelte';
	import Freshness from '#lib/components/Freshness.svelte';
	import TransactionsTable from '#lib/components/TransactionsTable.svelte';
	import NoticesTable from '#lib/components/NoticesTable.svelte';
	import StakesTable from '#lib/components/StakesTable.svelte';
	import CongressTrades from '#lib/components/congress/CongressTrades.svelte';
	import {
		tradeFiltersFromParams,
		tradeFiltersToParams,
		type TradeFilters
	} from '#lib/congress.js';
	import { paramsFromQuery, queryFromParams, toggle } from '#lib/feed.js';
	import { TRADE_TYPES } from '#lib/format.js';
	import {
		noticeFiltersFromParams,
		noticeFiltersToParams,
		type NoticeFilters
	} from '#lib/notices.js';
	import { stakeFiltersFromParams, stakeFiltersToParams, type StakeFilters } from '#lib/stakes.js';

	/** Each source has its own tab and filters; insider filings are the default. */
	const SOURCES = [
		{ value: 'insider', label: 'Insiders' },
		{ value: 'congress', label: 'Congress' },
		{ value: 'stakes', label: '5% holders' },
		{ value: 'notices', label: 'Form 144' }
	] as const;
	type Source = (typeof SOURCES)[number]['value'];
	const source = $derived<Source>(
		SOURCES.find((s) => s.value === page.url.searchParams.get('source'))?.value ?? 'insider'
	);

	function stakeFilters(): StakeFilters {
		return stakeFiltersFromParams(page.url.searchParams);
	}

	function setStakeFilters(next: StakeFilters) {
		const params = new URLSearchParams({ source: 'stakes' });
		stakeFiltersToParams(next, params);
		void goto(`/feed?${params}`, { replace: true, reset: false });
	}

	function noticeFilters(): NoticeFilters {
		return noticeFiltersFromParams(page.url.searchParams);
	}

	function setNoticeFilters(next: NoticeFilters) {
		const params = new URLSearchParams({ source: 'notices' });
		noticeFiltersToParams(next, params);
		void goto(`/feed?${params}`, { replace: true, reset: false });
	}

	const query = $derived(queryFromParams(page.url.searchParams));

	function congressFilters(): TradeFilters {
		return tradeFiltersFromParams(page.url.searchParams);
	}

	function setCongressFilters(next: TradeFilters) {
		const params = new URLSearchParams({ source: 'congress' });
		tradeFiltersToParams(next, params);
		void goto(`/feed?${params}`, { replace: true, reset: false });
	}

	function apply(next: FeedQuery) {
		const params = paramsFromQuery(next).toString();
		void goto(`/feed${params ? `?${params}` : ''}`, { replace: true, reset: false });
	}

	function update(changes: Partial<FeedQuery>) {
		apply({ ...query, ...changes });
	}

	const FORMS = ['3', '4', '5'] as const;
	const ROLES: { value: Role; label: string }[] = [
		{ value: 'director', label: 'Director' },
		{ value: 'officer', label: 'Officer' },
		{ value: 'ten_percent_owner', label: '10% owner' },
		{ value: 'other', label: 'Other' }
	];
	const MIN_VALUES = [
		{ value: 0, label: 'Any value' },
		{ value: 10_000, label: '$10K+' },
		{ value: 100_000, label: '$100K+' },
		{ value: 1_000_000, label: '$1M+' },
		{ value: 10_000_000, label: '$10M+' }
	];
	const PRESETS: { label: string; query: FeedQuery }[] = [
		{ label: 'Everything', query: {} },
		{ label: 'Open-market buys', query: { trade_type: ['open_market_buy'] } },
		{ label: 'Open-market sells', query: { trade_type: ['open_market_sell'] } },
		{
			label: 'Buys of $1M+',
			query: { trade_type: ['open_market_buy'], min_value: 1_000_000 }
		},
		{
			label: 'Unplanned sells by officers',
			query: { trade_type: ['open_market_sell'], role: ['officer'], exclude_planned: true }
		}
	];

	const chip =
		'rounded-full border px-2.5 py-0.5 text-xs transition-colors hover:bg-muted aria-pressed:border-foreground aria-pressed:bg-foreground aria-pressed:text-background';
	const control =
		'h-8 rounded-md border bg-background px-2 text-sm outline-none focus-visible:ring-2 focus-visible:ring-ring/50';
</script>

<svelte:head><title>Feed · carney</title></svelte:head>

<div class="space-y-4">
	<div class="flex flex-wrap items-baseline justify-between gap-2">
		<h1 class="text-2xl font-semibold tracking-tight">Feed</h1>
		{#if source === 'congress'}
			<Freshness source="congress-house" noun="House reports" />
		{:else if source === 'stakes'}
			<Freshness source="sec-13dg" noun="13D/G filings" />
		{:else if source === 'notices'}
			<Freshness source="sec-144" noun="Form 144 notices" />
		{:else}
			<Freshness />
		{/if}
	</div>

	<nav class="flex gap-1 border-b text-sm" aria-label="Disclosures">
		{#each SOURCES as s (s.value)}
			<a
				href={s.value === 'insider' ? '/feed' : `/feed?source=${s.value}`}
				class="-mb-px border-b-2 px-3 py-1.5 {source === s.value
					? 'border-foreground font-medium'
					: 'border-transparent text-muted-foreground hover:text-foreground'}"
				aria-current={source === s.value ? 'page' : undefined}
			>
				{s.label}
			</a>
		{/each}
	</nav>

	{#if source === 'congress'}
		<p class="text-sm text-muted-foreground">
			Members' trades as they stand, the latest reports first. A trade became public on its report's
			filing date; amounts are the ranges reported.
		</p>
		{#key source}
			<CongressTrades
				bind:filters={congressFilters, setCongressFilters}
				sort="filed_date"
				showMember
				wide
			/>
		{/key}
	{:else if source === 'stakes'}
		<p class="text-sm text-muted-foreground">
			Schedules 13D and 13G, the latest first: someone reporting 5% or more of a company's shares. A
			13D means the holder may seek to influence control; a 13G is passive. A filing became public
			on its filing date; the event that required it can be up to 10 days earlier (a 13D) or more (a
			13G).
		</p>
		{#key source}
			<StakesTable bind:filters={stakeFilters, setStakeFilters} wide showPurpose />
		{/key}
	{:else if source === 'notices'}
		<p class="text-sm text-muted-foreground">
			Form 144 notices, the latest first: an officer, director or other affiliate telling the SEC
			they mean to sell restricted or control shares, usually that day. The Form 4 column shows
			whether their Form 4s report open-market sales in the three months after.
		</p>
		{#key source}
			<NoticesTable bind:filters={noticeFilters, setNoticeFilters} wide />
		{/key}
	{:else}
		<div class="flex flex-wrap gap-2 text-sm">
			{#each PRESETS as preset (preset.label)}
				<button
					type="button"
					class="rounded-md px-2 py-1 text-muted-foreground hover:bg-muted hover:text-foreground"
					onclick={() => apply(preset.query)}
				>
					{preset.label}
				</button>
			{/each}
		</div>

		<section class="space-y-3 rounded-lg border p-3" aria-label="Filters">
			<div class="flex flex-wrap items-center gap-1.5">
				<span class="mr-1 w-16 text-xs text-muted-foreground">Type</span>
				{#each TRADE_TYPES as type (type.value)}
					<button
						type="button"
						class={chip}
						aria-pressed={query.trade_type?.includes(type.value) ?? false}
						onclick={() => update({ trade_type: toggle(query.trade_type, type.value) })}
					>
						{type.label}
					</button>
				{/each}
			</div>
			<div class="flex flex-wrap items-center gap-1.5">
				<span class="mr-1 w-16 text-xs text-muted-foreground">Role</span>
				{#each ROLES as role (role.value)}
					<button
						type="button"
						class={chip}
						aria-pressed={query.role?.includes(role.value) ?? false}
						onclick={() => update({ role: toggle(query.role, role.value) })}
					>
						{role.label}
					</button>
				{/each}
				<span class="mr-1 ml-4 text-xs text-muted-foreground">Form</span>
				{#each FORMS as form (form)}
					<button
						type="button"
						class={chip}
						aria-pressed={query.form?.includes(form) ?? false}
						onclick={() => update({ form: toggle(query.form, form) })}
					>
						{form}
					</button>
				{/each}
			</div>
			<div class="flex flex-wrap items-center gap-3 text-sm">
				<select
					class={control}
					aria-label="Minimum value"
					value={query.min_value ?? 0}
					onchange={(e) => update({ min_value: Number(e.currentTarget.value) || undefined })}
				>
					{#each MIN_VALUES as option (option.value)}
						<option value={option.value}>{option.label}</option>
					{/each}
				</select>
				<select
					class={control}
					aria-label="Securities"
					value={query.derivative === undefined || query.derivative === null
						? ''
						: String(query.derivative)}
					onchange={(e) => {
						const v = e.currentTarget.value;
						update({ derivative: v === '' ? undefined : v === 'true' });
					}}
				>
					<option value="">All securities</option>
					<option value="false">Shares only</option>
					<option value="true">Derivatives only</option>
				</select>
				<label class="flex items-center gap-1.5">
					<span class="text-xs text-muted-foreground">Disclosed from</span>
					<input
						type="date"
						class={control}
						value={query.since ?? ''}
						onchange={(e) => update({ since: e.currentTarget.value || undefined })}
					/>
				</label>
				<label class="flex items-center gap-1.5">
					<span class="text-xs text-muted-foreground">to</span>
					<input
						type="date"
						class={control}
						value={query.until ?? ''}
						onchange={(e) => update({ until: e.currentTarget.value || undefined })}
					/>
				</label>
				<label class="flex items-center gap-1.5">
					<input
						type="checkbox"
						checked={query.exclude_planned ?? false}
						onchange={(e) => update({ exclude_planned: e.currentTarget.checked })}
					/>
					Leave out 10b5-1 plan trades
				</label>
				<label class="flex items-center gap-1.5">
					<input
						type="checkbox"
						checked={query.holdings ?? false}
						onchange={(e) => update({ holdings: e.currentTarget.checked })}
					/>
					Include holdings
				</label>
				{#if page.url.search}
					<button type="button" class="ml-auto text-xs underline" onclick={() => apply({})}>
						Clear filters
					</button>
				{/if}
			</div>
		</section>

		<EventReturns {query} />

		<TransactionsTable
			{query}
			onSort={(sort: FeedSort, order: SortOrder) => update({ sort, order })}
		/>
	{/if}
</div>
