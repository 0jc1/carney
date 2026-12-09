<script lang="ts">
	/** A 5% holder: their stakes from Schedules 13D and 13G, latest per company, each with its
	 * history, and every filing (13D-3). */
	import { page } from '$app/state';
	import { api, unwrap } from '#lib/api/client.js';
	import type { HolderDetail } from '#lib/api/types.js';
	import Freshness from '#lib/components/Freshness.svelte';
	import StakesTable from '#lib/components/StakesTable.svelte';
	import { day, integer } from '#lib/format.js';
	import type { StakeFilters } from '#lib/stakes.js';

	let detail = $state<HolderDetail | null>(null);
	let error = $state('');
	let current = $state<StakeFilters>({ latest: true });
	let every = $state<StakeFilters>({});

	$effect(() => {
		const cik = page.params.cik ?? '';
		detail = null;
		error = '';
		current = { latest: true };
		every = {};
		api
			.GET('/api/holders/{cik}', { params: { path: { cik } } })
			.then(unwrap)
			.then((found) => (detail = found))
			.catch((e: unknown) => (error = e instanceof Error ? e.message : String(e)));
	});
</script>

<svelte:head>
	<title>{detail ? `${detail.name} · ` : ''}carney</title>
</svelte:head>

{#if error}
	<p class="text-sm text-destructive" role="alert">
		{error.startsWith('404')
			? `No 13D or 13G filings by CIK ${page.params.cik} are loaded.`
			: error}
	</p>
{:else if !detail}
	<p class="text-sm text-muted-foreground">Loading…</p>
{:else}
	<div class="space-y-8">
		<header class="space-y-1">
			<h1 class="text-2xl font-semibold tracking-tight">{detail.name}</h1>
			<p class="text-sm text-muted-foreground">
				5% holder · CIK {detail.cik} ·
				<a href={detail.sec_url} target="_blank" rel="noopener noreferrer" class="underline">
					filings on EDGAR ↗
				</a>
			</p>
			<p class="text-sm">
				{integer(detail.filings)} filing{detail.filings === 1 ? '' : 's'} about
				{integer(detail.companies)} compan{detail.companies === 1 ? 'y' : 'ies'}
				({detail.schedule_13d ? `${integer(detail.schedule_13d)} 13D` : 'all 13G'}),
				{detail.first_public === detail.last_public
					? `on ${day(detail.first_public)}`
					: `from ${day(detail.first_public)} to ${day(detail.last_public)}`}.
			</p>
			<Freshness source="sec-13dg" noun="13D/G filings" />
		</header>

		<section class="space-y-3">
			<h2 class="text-lg font-semibold">Stakes</h2>
			<p class="text-sm text-muted-foreground">
				Their latest filing about each company. A stake under 5% usually means they sold down and
				stopped reporting; “history” shows every filing about that company.
			</p>
			{#key detail.cik}
				<StakesTable
					holder={detail.cik}
					bind:filters={current}
					sort="percent"
					showHolder={false}
					empty="No stakes"
				/>
			{/key}
		</section>

		<section class="space-y-3">
			<h2 class="text-lg font-semibold">Every filing</h2>
			{#key detail.cik}
				<StakesTable holder={detail.cik} bind:filters={every} showHolder={false} showPurpose wide />
			{/key}
		</section>
	</div>
{/if}
