<script lang="ts">
	import { goto } from '$app/navigation';
	import { page } from '$app/state';
	import { api, unwrap } from '#lib/api/client.js';
	import type { SearchResults } from '#lib/api/types.js';
	import Freshness from '#lib/components/Freshness.svelte';
	import { chamberLabel, memberHref, seat } from '#lib/congress.js';
	import { day, integer, money, quarterLabel, roleText } from '#lib/format.js';

	const q = $derived(page.url.searchParams.get('q') ?? '');

	// What's in the box: follows the URL (the header search box navigates here), and typing.
	let text = $derived(q);
	let results = $state<SearchResults | null>(null);
	let error = $state('');
	let loading = $state(false);
	let request = 0;

	$effect(() => {
		const query = q.trim();
		const mine = ++request;
		error = '';
		if (!query) {
			results = null;
			return;
		}
		loading = true;
		api
			.GET('/api/search', { params: { query: { q: query, limit: 20 } } })
			.then(unwrap)
			.then((found) => {
				if (mine === request) results = found;
			})
			.catch((e: unknown) => {
				if (mine === request) error = e instanceof Error ? e.message : String(e);
			})
			.finally(() => {
				if (mine === request) loading = false;
			});
	});

	let timer: ReturnType<typeof setTimeout> | undefined;
	function typed() {
		clearTimeout(timer);
		timer = setTimeout(() => {
			const value = text.trim();
			void goto(value ? `/search?q=${encodeURIComponent(value)}` : '/search', {
				replace: true,
				reset: false
			});
		}, 250);
	}

	const MATCH: Record<string, string> = {
		cik: 'CIK',
		ticker: 'ticker',
		former_ticker: 'former ticker',
		name: ''
	};
</script>

<svelte:head><title>{q ? `${q} · ` : ''}Search · carney</title></svelte:head>

<div class="space-y-6">
	<div class="flex flex-wrap items-baseline justify-between gap-2">
		<h1 class="text-2xl font-semibold tracking-tight">Search</h1>
		<Freshness />
	</div>

	<input
		bind:value={text}
		oninput={typed}
		type="search"
		placeholder="Company name, ticker or CIK; insider, fund, 5% holder or member of Congress"
		aria-label="Search companies, insiders, funds, 5% holders and members of Congress"
		class="h-10 w-full max-w-xl rounded-md border bg-background px-3 outline-none focus-visible:ring-2 focus-visible:ring-ring/50"
	/>

	{#if error}
		<p class="text-sm text-destructive" role="alert">Search failed: {error}</p>
	{:else if results}
		<div class="grid gap-8 md:grid-cols-2 xl:grid-cols-3">
			<section class="space-y-2">
				<h2 class="text-sm font-medium text-muted-foreground">Companies</h2>
				{#each results.issuers as hit (hit.id)}
					<a
						href="/company/{hit.cik}"
						class="block rounded-md border p-3 transition-colors hover:bg-muted"
					>
						<div class="flex items-baseline gap-2">
							<span class="font-medium">{hit.name}</span>
							{#if hit.ticker}<span class="text-sm text-muted-foreground">{hit.ticker}</span>{/if}
							{#if MATCH[hit.match]}
								<span class="ml-auto text-xs text-muted-foreground">
									matched {MATCH[hit.match]}
								</span>
							{/if}
						</div>
						<div class="text-xs text-muted-foreground">
							CIK {hit.cik}
							{#if hit.sic_description}· {hit.sic_description}{/if}
							{#if hit.last_public_date}· last filing {day(hit.last_public_date)}{/if}
						</div>
					</a>
				{:else}
					<p class="text-sm text-muted-foreground">No companies found.</p>
				{/each}
			</section>
			<section class="space-y-2">
				<h2 class="text-sm font-medium text-muted-foreground">Insiders</h2>
				{#each results.filers as hit (hit.id)}
					<a
						href="/insider/{hit.cik}"
						class="block rounded-md border p-3 transition-colors hover:bg-muted"
					>
						<div class="flex items-baseline gap-2">
							<span class="font-medium">{hit.name}</span>
							{#if hit.kind === 'entity'}<span class="text-xs text-muted-foreground">
									entity
								</span>{/if}
							{#if MATCH[hit.match]}
								<span class="ml-auto text-xs text-muted-foreground">
									matched {MATCH[hit.match]}
								</span>
							{/if}
						</div>
						<div class="text-xs text-muted-foreground">
							{#if hit.latest_issuer}
								{hit.latest_roles ? roleText(hit.latest_roles) : ''} at {hit.latest_issuer.name}
							{/if}
							{#if hit.last_public_date}· last filing {day(hit.last_public_date)}{/if}
						</div>
					</a>
				{:else}
					<p class="text-sm text-muted-foreground">No insiders found.</p>
				{/each}
			</section>
			<section class="space-y-2">
				<h2 class="text-sm font-medium text-muted-foreground">Members of Congress</h2>
				{#each results.members as hit (hit.id)}
					<a
						href={memberHref(hit)}
						class="block rounded-md border p-3 transition-colors hover:bg-muted"
					>
						<div class="flex items-baseline gap-2">
							<span class="font-medium">{hit.name}</span>
							{#if seat(hit)}<span class="text-sm text-muted-foreground">{seat(hit)}</span>{/if}
						</div>
						<div class="text-xs text-muted-foreground">
							{hit.bioguide_id
								? `${hit.current ? '' : 'Former '}${chamberLabel(hit.chamber)}`
								: 'Unmatched report filer'}
							{#if hit.reports}
								· {integer(hit.reports)} trade report{hit.reports === 1 ? '' : 's'}, latest {day(
									hit.last_filed
								)}
							{/if}
						</div>
					</a>
				{:else}
					<p class="text-sm text-muted-foreground">No members of Congress found.</p>
				{/each}
			</section>
			<section class="space-y-2">
				<h2 class="text-sm font-medium text-muted-foreground">Funds (13F managers)</h2>
				{#each results.managers as hit (hit.id)}
					<a
						href="/fund/{hit.cik}"
						class="block rounded-md border p-3 transition-colors hover:bg-muted"
					>
						<div class="flex items-baseline gap-2">
							<span class="font-medium">{hit.name}</span>
							{#if MATCH[hit.match]}
								<span class="ml-auto text-xs text-muted-foreground">
									matched {MATCH[hit.match]}
								</span>
							{/if}
						</div>
						<div class="text-xs text-muted-foreground">
							CIK {hit.cik}
							{#if hit.quarter}
								· {money(hit.long_value)} in {integer(hit.positions)} positions, {quarterLabel(
									hit.quarter
								)}
							{/if}
						</div>
					</a>
				{:else}
					<p class="text-sm text-muted-foreground">No funds found.</p>
				{/each}
			</section>
			<section class="space-y-2">
				<h2 class="text-sm font-medium text-muted-foreground">5% holders (13D and 13G)</h2>
				{#each results.holders as hit (hit.id)}
					<a
						href="/holder/{hit.cik}"
						class="block rounded-md border p-3 transition-colors hover:bg-muted"
					>
						<div class="flex items-baseline gap-2">
							<span class="font-medium">{hit.name}</span>
							{#if MATCH[hit.match]}
								<span class="ml-auto text-xs text-muted-foreground">
									matched {MATCH[hit.match]}
								</span>
							{/if}
						</div>
						<div class="text-xs text-muted-foreground">
							CIK {hit.cik} · stakes in {integer(hit.companies)} compan{hit.companies === 1
								? 'y'
								: 'ies'}
							{#if hit.last_public_date}· latest {day(hit.last_public_date)}{/if}
						</div>
					</a>
				{:else}
					<p class="text-sm text-muted-foreground">No 5% holders found.</p>
				{/each}
			</section>
		</div>
	{:else if loading}
		<p class="text-sm text-muted-foreground">Searching…</p>
	{:else}
		<p class="text-sm text-muted-foreground">
			Names match when every word appears, in any order: “tim cook” finds COOK TIMOTHY D.
		</p>
	{/if}
</div>
