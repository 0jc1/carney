<script lang="ts">
	/** Equity curves (BT-5): the strategy, "as-held" and the benchmarks from the same capital, with
	 * the holdout shaded (BT-6). Values may be rebased to 1 to compare runs (BT-12). */
	import { onDestroy, onMount } from 'svelte';
	import { LineChart } from 'echarts/charts';
	import {
		DataZoomComponent,
		GridComponent,
		LegendComponent,
		MarkAreaComponent,
		TooltipComponent
	} from 'echarts/components';
	import * as echarts from 'echarts/core';
	import { CanvasRenderer } from 'echarts/renderers';
	import { cssColor } from '#lib/chart.js';
	import { money } from '#lib/format.js';

	echarts.use([
		LineChart,
		GridComponent,
		LegendComponent,
		TooltipComponent,
		MarkAreaComponent,
		DataZoomComponent,
		CanvasRenderer
	]);

	export interface Curve {
		name: string;
		/** [ISO date, value] pairs; null values leave a gap. */
		points: [string, number | null][];
		/** Drawn dashed and lighter (as-held, benchmarks). */
		muted?: boolean;
	}

	let {
		curves,
		holdoutFrom = null,
		rebased = false,
		label = 'Equity curves'
	}: {
		curves: Curve[];
		holdoutFrom?: string | null;
		rebased?: boolean;
		label?: string;
	} = $props();

	let element: HTMLDivElement;
	let chart: echarts.ECharts | null = null;
	let observer: ResizeObserver | null = null;

	const PALETTE = [
		'--chart-value',
		'--chart-1',
		'--chart-2',
		'--chart-4',
		'--chart-3',
		'--chart-5'
	];

	function format(value: number): string {
		return rebased ? value.toFixed(3) : money(value);
	}

	function render() {
		if (!chart) return;
		const text = cssColor('--muted-foreground', '#888');
		const grid = cssColor('--border', '#ddd');
		const last = curves
			.flatMap((c) => c.points.map((p) => p[0]))
			.sort()
			.at(-1);
		chart.setOption(
			{
				animation: false,
				grid: { left: 8, right: 16, top: 36, bottom: 48, containLabel: true },
				legend: { top: 0, textStyle: { color: text }, type: 'scroll' },
				tooltip: {
					trigger: 'axis',
					valueFormatter: (v: unknown) => (typeof v === 'number' ? format(v) : '—')
				},
				xAxis: {
					type: 'time',
					axisLabel: { color: text, hideOverlap: true },
					axisLine: { lineStyle: { color: grid } }
				},
				yAxis: {
					type: 'value',
					scale: true,
					axisLabel: { color: text, formatter: (v: number) => format(v) },
					splitLine: { lineStyle: { color: grid } }
				},
				dataZoom: [
					{ type: 'inside' },
					{ type: 'slider', height: 18, bottom: 8, textStyle: { color: text } }
				],
				series: curves.map((c, i) => ({
					name: c.name,
					type: 'line',
					showSymbol: false,
					connectNulls: false,
					data: c.points,
					color: cssColor(PALETTE[i % PALETTE.length], '#4a7'),
					lineStyle: { width: c.muted ? 1.25 : 2, type: c.muted ? 'dashed' : 'solid' },
					emphasis: { focus: 'series' },
					...(i === 0 && holdoutFrom && last && holdoutFrom <= last
						? {
								markArea: {
									silent: true,
									itemStyle: { color: cssColor('--estimate', '#d90'), opacity: 0.08 },
									label: {
										color: text,
										position: 'insideTop',
										formatter: 'Holdout: the only out-of-sample evidence'
									},
									data: [[{ xAxis: holdoutFrom }, { xAxis: last }]]
								}
							}
						: {})
				}))
			},
			{ notMerge: true }
		);
	}

	onMount(() => {
		chart = echarts.init(element, undefined, { renderer: 'canvas' });
		observer = new ResizeObserver(() => chart?.resize());
		observer.observe(element);
		render();
	});

	$effect(() => {
		void curves;
		void holdoutFrom;
		void rebased;
		render();
	});

	onDestroy(() => {
		observer?.disconnect();
		chart?.dispose();
	});
</script>

<div bind:this={element} class="h-72 w-full sm:h-96" role="img" aria-label={label}></div>
