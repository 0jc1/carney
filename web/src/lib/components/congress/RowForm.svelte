<script lang="ts">
	import type { CongressRow, CongressRowBody } from '#lib/api/types.js';

	/** The amount ranges on the House and Senate forms. */
	const AMOUNTS = [
		'$1,001 - $15,000',
		'$15,001 - $50,000',
		'$50,001 - $100,000',
		'$100,001 - $250,000',
		'$250,001 - $500,000',
		'$500,001 - $1,000,000',
		'$1,000,001 - $5,000,000',
		'$5,000,001 - $25,000,000',
		'$25,000,001 - $50,000,000',
		'Over $50,000,000',
		'Over $1,000,000'
	];
	const OWNERS = { self: 'Self', spouse: 'Spouse', joint: 'Joint', dependent: 'Dependent child' };
	const TYPES = {
		purchase: 'Purchase',
		sale: 'Sale',
		partial_sale: 'Partial sale',
		exchange: 'Exchange'
	};
	const CLASSES = {
		stock: 'Stock',
		etf: 'ETF',
		option: 'Option',
		fund: 'Mutual fund',
		bond: 'Bond',
		government: 'Government security',
		crypto: 'Crypto',
		other: 'Other'
	};

	let {
		initial = null,
		corrects = null,
		submitLabel = 'Add row',
		onsubmit,
		oncancel
	}: {
		/** A row to start from (the row being edited or corrected). */
		initial?: CongressRow | null;
		/** The parsed row this one corrects. */
		corrects?: number | null;
		submitLabel?: string;
		/** Returns field errors by field name, or null when saved. */
		onsubmit: (body: CongressRowBody) => Promise<Record<string, string> | null>;
		oncancel?: () => void;
	} = $props();

	type Fields = Required<
		Pick<CongressRowBody, 'owner' | 'asset_class' | 'txn_type' | 'filing_status'>
	> & {
		asset_text: string;
		ticker: string;
		txn_date: string;
		notification_date: string;
		amount: string;
		description: string;
		comment: string;
	};

	function start(): Fields {
		return {
			owner: (initial?.owner ?? 'self') as CongressRowBody['owner'],
			asset_text: initial?.asset_text ?? '',
			ticker: initial?.stated_ticker ?? '',
			asset_class: (initial?.asset_class ?? 'stock') as CongressRowBody['asset_class'],
			txn_type: (initial?.txn_type ?? 'purchase') as CongressRowBody['txn_type'],
			txn_date: initial?.txn_date ?? '',
			notification_date: initial?.notification_date ?? '',
			amount: initial?.amount_text ?? '',
			filing_status: initial?.filing_status === 'amended' ? 'amended' : 'new',
			description: initial?.description ?? '',
			comment: initial?.comment ?? ''
		};
	}

	let form = $state(start());
	let errors = $state<Record<string, string>>({});
	let saving = $state(false);

	async function submit(e: SubmitEvent) {
		e.preventDefault();
		saving = true;
		try {
			const found = await onsubmit({
				...form,
				ticker: form.ticker.trim() || null,
				notification_date: form.notification_date || null,
				description: form.description.trim() || null,
				comment: form.comment.trim() || null,
				corrects_row_no: corrects
			});
			errors = found ?? {};
			if (!found) form = start();
		} finally {
			saving = false;
		}
	}

	const control =
		'h-8 w-full rounded-md border bg-background px-2 text-sm outline-none focus-visible:ring-2 focus-visible:ring-ring/50 aria-invalid:border-destructive';
	const button =
		'rounded-md border px-3 py-1.5 text-sm hover:bg-muted disabled:pointer-events-none disabled:opacity-50';
</script>

{#snippet error(field: string)}
	{#if errors[field]}<span class="text-xs text-destructive" role="alert">{errors[field]}</span>{/if}
{/snippet}

<form class="grid gap-3 text-sm sm:grid-cols-2 lg:grid-cols-4" onsubmit={submit}>
	<label class="space-y-1 sm:col-span-2">
		<span class="text-xs text-muted-foreground">Asset, as the report names it</span>
		<input
			class={control}
			bind:value={form.asset_text}
			required
			maxlength="300"
			aria-invalid={!!errors.asset_text}
		/>
		{@render error('asset_text')}
	</label>
	<label class="space-y-1">
		<span class="text-xs text-muted-foreground">Ticker, if stated</span>
		<input class={control} bind:value={form.ticker} maxlength="16" aria-invalid={!!errors.ticker} />
		{@render error('ticker')}
	</label>
	<label class="space-y-1">
		<span class="text-xs text-muted-foreground">Asset type</span>
		<select class={control} bind:value={form.asset_class}>
			{#each Object.entries(CLASSES) as [value, label] (value)}
				<option {value}>{label}</option>
			{/each}
		</select>
	</label>
	<label class="space-y-1">
		<span class="text-xs text-muted-foreground">Owner</span>
		<select class={control} bind:value={form.owner}>
			{#each Object.entries(OWNERS) as [value, label] (value)}
				<option {value}>{label}</option>
			{/each}
		</select>
	</label>
	<label class="space-y-1">
		<span class="text-xs text-muted-foreground">Type</span>
		<select class={control} bind:value={form.txn_type}>
			{#each Object.entries(TYPES) as [value, label] (value)}
				<option {value}>{label}</option>
			{/each}
		</select>
	</label>
	<label class="space-y-1">
		<span class="text-xs text-muted-foreground">Trade date</span>
		<input
			type="date"
			class={control}
			bind:value={form.txn_date}
			required
			aria-invalid={!!errors.txn_date}
		/>
		{@render error('txn_date')}
	</label>
	<label class="space-y-1">
		<span class="text-xs text-muted-foreground">Notification date</span>
		<input type="date" class={control} bind:value={form.notification_date} />
	</label>
	<label class="space-y-1 sm:col-span-2">
		<span class="text-xs text-muted-foreground">Amount, as a range</span>
		<input
			class={control}
			bind:value={form.amount}
			list="congress-amounts"
			required
			placeholder="$1,001 - $15,000"
			aria-invalid={!!errors.amount}
		/>
		<datalist id="congress-amounts">
			{#each AMOUNTS as amount (amount)}<option value={amount}></option>{/each}
		</datalist>
		{@render error('amount')}
	</label>
	<label class="space-y-1">
		<span class="text-xs text-muted-foreground">Filing status</span>
		<select class={control} bind:value={form.filing_status}>
			<option value="new">New</option>
			<option value="amended">Amended</option>
		</select>
	</label>
	<label class="space-y-1 sm:col-span-2 lg:col-span-4">
		<span class="text-xs text-muted-foreground">Description</span>
		<input class={control} bind:value={form.description} maxlength="2000" />
	</label>
	<label class="space-y-1 sm:col-span-2 lg:col-span-4">
		<span class="text-xs text-muted-foreground">Comment</span>
		<input class={control} bind:value={form.comment} maxlength="2000" />
	</label>
	<div class="flex flex-wrap items-center gap-3 sm:col-span-2 lg:col-span-4">
		<button type="submit" class={button} disabled={saving}>{submitLabel}</button>
		{#if oncancel}
			<button type="button" class="text-xs underline" onclick={oncancel}>Cancel</button>
		{/if}
		{@render error('corrects_row_no')}
		{@render error('row')}
		{@render error('form')}
	</div>
</form>
