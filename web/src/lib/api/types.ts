import type { components, operations } from './schema';

type Schemas = components['schemas'];

export type Transaction = Schemas['Transaction'];
export type TransactionPage = Schemas['TransactionPage'];
export type Owner = Schemas['Owner'];
export type Roles = Schemas['Roles'];
export type IssuerRef = Schemas['IssuerRef'];
export type IssuerDetail = Schemas['IssuerDetail'];
export type FilerDetail = Schemas['FilerDetail'];
export type Relationship = Schemas['Relationship'];
export type TradeTotals = Schemas['TradeTotals'];
export type ActivityWindow = Schemas['ActivityWindow'];
export type SearchResults = Schemas['SearchResults'];
export type Status = Schemas['Status'];
export type SourceStatus = Schemas['SourceStatus'];
export type PriceStatus = Schemas['PriceStatus'];
export type IssuerChart = Schemas['IssuerChart'];
export type ChartBar = Schemas['ChartBar'];
export type TradeDay = Schemas['TradeDay'];
export type SecurityPrices = Schemas['SecurityPrices'];
export type FilerReturns = Schemas['FilerReturns'];
export type TradeReturns = Schemas['TradeReturns'];
export type HorizonReturn = Schemas['HorizonReturn'];
export type ReturnSummary = Schemas['ReturnSummary'];
export type ReturnStats = Schemas['ReturnStats'];
export type Run = Schemas['Run'];
export type Failure = Schemas['Failure'];
export type FailureDetail = Schemas['FailureDetail'];
export type Job = Schemas['Job'];
export type SourceFreshness = Schemas['SourceFreshness'];
export type Coverage = Schemas['Coverage'];
export type CusipStatus = Schemas['CusipStatus'];
export type CusipMapping = Schemas['CusipMapping'];
export type CusipOverrideBody = Schemas['Override'];
export type CusipQuery = NonNullable<
	operations['list_cusips_api_cusips_get']['parameters']['query']
>;
export type CongressAsset = Schemas['AssetMapping'];
export type CongressAssetQuery = NonNullable<
	operations['list_assets_api_congress_assets_get']['parameters']['query']
>;
export type CongressDocument = Schemas['CongressDocumentInfo'];
export type CongressDocumentDetail = Schemas['CongressDocumentDetail'];
export type CongressRow = Schemas['CongressRow'];
export type CongressRowBody = Schemas['RowBody'];
export type CongressDocumentQuery = NonNullable<
	operations['list_documents_api_congress_documents_get']['parameters']['query']
>;
export type MemberDetail = Schemas['MemberDetail'];
export type MemberTrade = Schemas['MemberTrade'];
export type CongressTradeQuery = NonNullable<
	operations['congress_trades_api_congress_trades_get']['parameters']['query']
>;
export type ChartEvent = Schemas['ChartEvent'];
export type Stake = Schemas['Stake'];
export type StakeDetail = Schemas['StakeDetail'];
export type StakeQuery = NonNullable<
	operations['list_stakes_api_stakes_get']['parameters']['query']
>;
export type Notice = Schemas['Form144Notice'];
export type NoticeDetail = Schemas['Form144NoticeDetail'];
export type NoticeQuery = NonNullable<
	operations['list_notices_api_notices_get']['parameters']['query']
>;
export type HolderDetail = Schemas['HolderDetail'];
export type HolderHit = Schemas['HolderHit'];
export type MemberTradeQuery = NonNullable<
	operations['member_trades_api_members__ref__trades_get']['parameters']['query']
>;
export type MemberHolding = Schemas['Holding'];
export type MemberHoldings = Schemas['Holdings'];
export type MemberReturns = Schemas['MemberReturns'];
export type MemberTradeReturns = Schemas['MemberTradeReturns'];
export type MemberReturnSummary = Schemas['MemberReturnSummary'];
export type EntryReturns = Schemas['EntryReturns'];
export type LagStats = Schemas['LagStats'];
export type PoliticianRef = Schemas['PoliticianRef'];
export type UnmatchedFiler = Schemas['UnmatchedFiler'];
export type JobRequest =
	operations['queue_job_api_jobs_post']['requestBody']['content']['application/json'];
export type TradeType = NonNullable<Transaction['trade_type']>;
export type Role = NonNullable<FeedQuery['role']>[number];

/** Feed filters and sort order, as the API takes them (without paging). */
export type FeedQuery = Omit<
	NonNullable<operations['transactions_api_insider_transactions_get']['parameters']['query']>,
	'cursor' | 'limit'
>;
export type FeedSort = NonNullable<FeedQuery['sort']>;
export type SortOrder = NonNullable<FeedQuery['order']>;
export type ManagerDetail = Schemas['ManagerDetail'];
export type FundQuarter = Schemas['FundQuarter'];
export type FundHolding = Schemas['FundHolding'];
export type FundFiling = Schemas['FundFiling'];
export type HoldingsPage = Schemas['HoldingsPage'];
export type SectorWeight = Schemas['SectorWeight'];
export type PositionPoint = Schemas['PositionPoint'];
export type HoldingsQuery = NonNullable<
	operations['manager_holdings_api_managers__cik__holdings_get']['parameters']['query']
>;
export type ConsensusPage = Schemas['ConsensusPage'];
export type ConsensusRow = Schemas['ConsensusRow'];
export type ConsensusQuery = NonNullable<
	operations['consensus_screener_api_screeners_13f_get']['parameters']['query']
>;
export type ManagerHit = Schemas['ManagerHit'];
export type IssuerOwnership = Schemas['IssuerOwnership'];
export type OwnershipQuarter = Schemas['OwnershipQuarter'];
export type Holder = Schemas['Holder'];
export type HoldersPage = Schemas['HoldersPage'];
export type HoldersQuery = NonNullable<
	operations['issuer_holders_api_issuers__cik__holders_get']['parameters']['query']
>;
export type ClusterPage = Schemas['ClusterPage'];
export type ClusterRow = Schemas['ClusterRow'];
export type ClusterQuery = NonNullable<
	operations['insider_clusters_api_screeners_insider_clusters_get']['parameters']['query']
>;
export type EventReturns = Schemas['EventReturns'];
export type EventSummary = Schemas['EventSummary'];
export type StrategyInfo = Schemas['StrategyInfo'];
export type RunSummary = Schemas['RunSummary'];
export type RunDetail = Schemas['RunDetail'];
export type BacktestPage = Schemas['BacktestPage'];
export type BacktestReport = Schemas['Report'];
export type PeriodReport = Schemas['PeriodReport'];
export type CurveStats = Schemas['CurveStats'];
export type BiasReport = Schemas['BiasReport'];
export type EquityCurves = Schemas['EquityCurves'];
export type TradeRow = Schemas['TradeRow'];
export type TradePage = Schemas['TradePage'];
