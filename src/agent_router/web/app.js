/* agent router 公开版界面脚本：纯原生 JS，无框架、无外部依赖
 * T6：会话与消息接真实后端（/api/sessions），所有用户文本一律用 textContent 渲染。 */
(function () {
  "use strict";

  var STORAGE_KEY = "agent-router.activeSessionId";
  var SESSION_AGENTS_KEY = "agent-router.sessionAgents";
  var MAX_FILE_BYTES = 20 * 1024 * 1024;
  // 内置供应商兜底列表（接口没返回供应商时用，和 T29 设置卡片的 PRESETS 一致）
  var FALLBACK_PROVIDER_PRESETS = [
    { id: "deepseek", name: "DeepSeek（深度求索）", model: "deepseek-v4-flash" },
    { id: "kimi", name: "Kimi（月之暗面）", model: "kimi-latest" },
    { id: "qwen", name: "通义千问（DashScope）", model: "qwen-max" },
    { id: "zhipu", name: "智谱 GLM", model: "glm-4.5" },
    { id: "siliconflow", name: "硅基流动 SiliconFlow", model: "deepseek-ai/DeepSeek-V3" },
    { id: "doubao", name: "火山方舟（豆包）", model: "doubao-seed-1-6-250615" },
    { id: "minimax", name: "MiniMax", model: "MiniMax-M2" },
    { id: "openai", name: "OpenAI", model: "gpt-5" },
    { id: "anthropic", name: "Anthropic（Claude）", model: "claude-sonnet-5-5" },
    { id: "hunyuan", name: "腾讯混元", model: "hunyuan-turbos-latest" }
  ];

  var workspace = document.getElementById("workspace");
  var sessionList = document.getElementById("sessionList");
  var sessionCount = document.getElementById("sessionCount");
  var sessionItemTemplate = document.getElementById("sessionItemTemplate");
  var searchInput = document.getElementById("searchInput");
  var newSessionBtn = document.getElementById("newSessionBtn");
  var agentNewSessionBtn = document.getElementById("agentNewSessionBtn");
  var sessionAgentOverlay = document.getElementById("sessionAgentOverlay");
  var sessionAgentList = document.getElementById("sessionAgentList");
  var sessionAgentError = document.getElementById("sessionAgentError");
  var sessionAgentConfirmBtn = document.getElementById("sessionAgentConfirmBtn");
  var sessionAgentCancelBtn = document.getElementById("sessionAgentCancelBtn");
  var sessionAgentCloseBtn = document.getElementById("sessionAgentCloseBtn");
  // T33 群聊：新建群聊弹窗、群成员状态条、@名字联想、工作过程模板
  var newGroupBtn = document.getElementById("newGroupBtn");
  var groupModeEntry = document.getElementById("groupModeEntry");
  var sessionFilterClearBtn = document.getElementById("sessionFilterClearBtn");
  var groupMemberBar = document.getElementById("groupMemberBar");
  var groupWorkTemplate = document.getElementById("groupWorkTemplate");
  var mentionPopover = document.getElementById("mentionPopover");
  var mentionList = document.getElementById("mentionList");
  var groupCreateOverlay = document.getElementById("groupCreateOverlay");
  var groupCreateCloseBtn = document.getElementById("groupCreateCloseBtn");
  var groupTitleInput = document.getElementById("groupTitleInput");
  var groupPickCount = document.getElementById("groupPickCount");
  var groupMemberList = document.getElementById("groupMemberList");
  var groupCreateError = document.getElementById("groupCreateError");
  var groupCreateCancelBtn = document.getElementById("groupCreateCancelBtn");
  var groupCreateConfirmBtn = document.getElementById("groupCreateConfirmBtn");
  var chatTitle = document.getElementById("chatTitle");
  var chatSub = document.getElementById("chatSub");
  var panelChat = document.getElementById("panel-chat");
  var feedScroll = document.getElementById("feedScroll");
  var messageFeed = document.getElementById("messageFeed");
  // T35 会话详细信息条
  var sessionStats = document.getElementById("sessionStats");
  var statsSummary = document.getElementById("statsSummary");
  var statsToggle = document.getElementById("statsToggle");
  var statsDetail = document.getElementById("statsDetail");
  var statsConversation = document.getElementById("statsConversation");
  var statsTokens = document.getElementById("statsTokens");
  var statsSessions = document.getElementById("statsSessions");
  var statsTools = document.getElementById("statsTools");
  var statsCode = document.getElementById("statsCode");
  var composer = document.getElementById("composer");
  var messageInput = document.getElementById("messageInput");
  var sendBtn = document.getElementById("sendBtn");
  var coordinatorToggle = document.getElementById("coordinatorToggle");
  var voiceLevelSelect = document.getElementById("voiceLevel");
  var attachBtn = document.getElementById("attachBtn");
  var fileInput = document.getElementById("fileInput");
  var pendingFiles = document.getElementById("pendingFiles");
  var tabbar = document.getElementById("tabbar");
  var toastEl = document.getElementById("toast");
  var versionText = document.getElementById("versionText");
  var serviceChip = document.getElementById("serviceChip");
  var serviceText = document.getElementById("serviceText");

  // T20 首次向导与关于
  var wizardOverlay = document.getElementById("wizardOverlay");
  var wizardProgress = document.getElementById("wizardProgress");
  var wizardPrevBtn = document.getElementById("wizardPrevBtn");
  var wizardNextBtn = document.getElementById("wizardNextBtn");
  var wizardStepText = document.getElementById("wizardStepText");
  var wizardDirInput = document.getElementById("wizardDirInput");
  var wizardDirTestBtn = document.getElementById("wizardDirTestBtn");
  var wizardDirResult = document.getElementById("wizardDirResult");
  var wizardBrowseBtn = document.getElementById("wizardBrowseBtn");
  var wizardBrowsePanel = document.getElementById("wizardBrowsePanel");
  var wizardBrowseUpBtn = document.getElementById("wizardBrowseUpBtn");
  var wizardBrowsePath = document.getElementById("wizardBrowsePath");
  var wizardBrowsePickBtn = document.getElementById("wizardBrowsePickBtn");
  var wizardBrowseList = document.getElementById("wizardBrowseList");
  var wizardCliList = document.getElementById("wizardCliList");
  var wizardCliLater = document.getElementById("wizardCliLater");
  var wizardCliTestBtn = document.getElementById("wizardCliTestBtn");
  var wizardCliResult = document.getElementById("wizardCliResult");
  var wizardProviderSelect = document.getElementById("wizardProviderSelect");
  var wizardBaseUrl = document.getElementById("wizardBaseUrl");
  var wizardModel = document.getElementById("wizardModel");
  var wizardApiKey = document.getElementById("wizardApiKey");
  var wizardKeyMasked = document.getElementById("wizardKeyMasked");
  var wizardKeyTestBtn = document.getElementById("wizardKeyTestBtn");
  var wizardKeyResult = document.getElementById("wizardKeyResult");
  var wizardSummaryDir = document.getElementById("wizardSummaryDir");
  var wizardSummaryCli = document.getElementById("wizardSummaryCli");
  var wizardSummaryProvider = document.getElementById("wizardSummaryProvider");
  var wizardSummaryRefreshBtn = document.getElementById("wizardSummaryRefreshBtn");
  var wizardFinishResult = document.getElementById("wizardFinishResult");
  var aboutVersion = document.getElementById("aboutVersion");
  var aboutVersionState = document.getElementById("aboutVersionState");
  var updateUrlInput = document.getElementById("updateUrlInput");
  var saveUpdateUrlBtn = document.getElementById("saveUpdateUrlBtn");
  var checkUpdateBtn = document.getElementById("checkUpdateBtn");
  var updateResult = document.getElementById("updateResult");
  var updateDownloadLink = document.getElementById("updateDownloadLink");
  var enginesState = document.getElementById("enginesState");
  var engineStatusList = document.getElementById("engineStatusList");
  var taskDot = document.getElementById("taskDot");
  var taskStatus = document.getElementById("taskStatus");
  var taskDesc = document.getElementById("taskDesc");
  var taskCount = document.getElementById("taskCount");
  var taskMeta = document.getElementById("taskMeta");
  var taskElapsed = document.getElementById("taskElapsed");
  var taskTokens = document.getElementById("taskTokens");
  var taskActions = document.getElementById("taskActions");
  var taskPlaceholder = document.getElementById("taskPlaceholder");
  var stopTaskBtn = document.getElementById("stopTaskBtn");
  var retryTaskBtn = document.getElementById("retryTaskBtn");
  var stepList = document.getElementById("stepList");
  var taskOverviewList = document.getElementById("taskOverviewList");
  var taskOverviewCount = document.getElementById("taskOverviewCount");
  var taskDeleteConfirmModal = document.getElementById("taskDeleteConfirmModal");
  var taskDeleteConfirmOkBtn = document.getElementById("taskDeleteConfirmOkBtn");
  var taskDeleteConfirmCancelBtn = document.getElementById("taskDeleteConfirmCancelBtn");
  var reviewBox = document.getElementById("reviewBox");
  var sendNotesBtn = document.getElementById("sendNotesBtn");
  var showDraftBtn = document.getElementById("showDraftBtn");
  var reviewDraft = document.getElementById("reviewDraft");
  var reviewDraftText = document.getElementById("reviewDraftText");
  var copyDraftBtn = document.getElementById("copyDraftBtn");
  var reviewDiffNote = document.getElementById("reviewDiffNote");
  var reviewFiles = document.getElementById("reviewFiles");
  var reviewFollowups = document.getElementById("reviewFollowups");

  // T11 Git 集成
  var panelGit = document.getElementById("panel-git");
  var gitOpenBtn = document.getElementById("gitOpenBtn");
  var gitBackBtn = document.getElementById("gitBackBtn");
  var gitAddRemoteBtn = document.getElementById("gitAddRemoteBtn");
  var gitRemoteList = document.getElementById("gitRemoteList");
  var gitRemoteForm = document.getElementById("gitRemoteForm");
  var gitRemoteId = document.getElementById("gitRemoteId");
  var gitPlatform = document.getElementById("gitPlatform");
  var gitOwner = document.getElementById("gitOwner");
  var gitRepo = document.getElementById("gitRepo");
  var gitBaseUrl = document.getElementById("gitBaseUrl");
  var gitToken = document.getElementById("gitToken");
  var gitDefaultBranch = document.getElementById("gitDefaultBranch");
  var gitCancelRemoteBtn = document.getElementById("gitCancelRemoteBtn");
  var gitIssueState = document.getElementById("gitIssueState");
  var gitIssuesTitle = document.getElementById("gitIssuesTitle");
  var gitTaskDir = document.getElementById("gitTaskDir");
  var gitIssueBranch = document.getElementById("gitIssueBranch");
  var gitIssueList = document.getElementById("gitIssueList");
  var gitTaskBox = document.getElementById("gitTaskBox");
  var gitBranchBtn = document.getElementById("gitBranchBtn");
  var gitPrDraftBtn = document.getElementById("gitPrDraftBtn");
  var gitCiBtn = document.getElementById("gitCiBtn");
  var gitTaskNote = document.getElementById("gitTaskNote");
  var gitPrForm = document.getElementById("gitPrForm");
  var gitPrTitle = document.getElementById("gitPrTitle");
  var gitPrBody = document.getElementById("gitPrBody");
  var gitPrCreateBtn = document.getElementById("gitPrCreateBtn");
  var gitPrCancelBtn = document.getElementById("gitPrCancelBtn");
  var gitCiBox = document.getElementById("gitCiBox");

  // T14a 手机接入与通知
  var mobileOpenBtn = document.getElementById("mobileOpenBtn");
  var settingsOpenBtn = document.getElementById("settingsOpenBtn");
  var panelSettings = document.getElementById("panel-settings");
  var panelMobile = document.getElementById("panel-mobile");
  var settingsBackBtn = document.getElementById("settingsBackBtn");
  var mobileBackBtn = document.getElementById("mobileBackBtn");
  var mobileState = document.getElementById("mobileState");
  var mobileEnableBtn = document.getElementById("mobileEnableBtn");
  var mobileDisableBtn = document.getElementById("mobileDisableBtn");
  var mobileNewCodeBtn = document.getElementById("mobileNewCodeBtn");
  var mobileBox = document.getElementById("mobileBox");
  var mobileAddresses = document.getElementById("mobileAddresses");
  var mobileQr = document.getElementById("mobileQr");
  var mobileCode = document.getElementById("mobileCode");
  var mobileCountdown = document.getElementById("mobileCountdown");
  var mobileDevices = document.getElementById("mobileDevices");
  var notifyBuiltin = document.getElementById("notifyBuiltin");
  var notifyCustomForm = document.getElementById("notifyCustomForm");
  var notifyCustomName = document.getElementById("notifyCustomName");
  var notifyCustomFormat = document.getElementById("notifyCustomFormat");
  var notifyCustomUrl = document.getElementById("notifyCustomUrl");
  var notifyCustomList = document.getElementById("notifyCustomList");
  var notifyTestBtn = document.getElementById("notifyTestBtn");
  var notifyRecords = document.getElementById("notifyRecords");

  // T14b 远程主机（SSH）
  var remoteCount = document.getElementById("remoteCount");
  var remoteCloudForm = document.getElementById("remoteCloudForm");
  var remoteCloudIp = document.getElementById("remoteCloudIp");
  var remoteCloudPort = document.getElementById("remoteCloudPort");
  var remoteCloudName = document.getElementById("remoteCloudName");
  var remoteCloudUser = document.getElementById("remoteCloudUser");
  var remoteCloudAuth = document.getElementById("remoteCloudAuth");
  var remoteCloudKeyField = document.getElementById("remoteCloudKeyField");
  var remoteCloudPassField = document.getElementById("remoteCloudPassField");
  var remoteCloudKeyPath = document.getElementById("remoteCloudKeyPath");
  var remoteCloudPassword = document.getElementById("remoteCloudPassword");
  var remoteProbeBtn = document.getElementById("remoteProbeBtn");
  var remoteProbeResult = document.getElementById("remoteProbeResult");
  var remoteAddBtn = document.getElementById("remoteAddBtn");
  var remoteHostList = document.getElementById("remoteHostList");
  var remoteHostForm = document.getElementById("remoteHostForm");
  var remoteHostId = document.getElementById("remoteHostId");
  var remoteHostName = document.getElementById("remoteHostName");
  var remoteHostAddress = document.getElementById("remoteHostAddress");
  var remoteHostPort = document.getElementById("remoteHostPort");
  var remoteHostUser = document.getElementById("remoteHostUser");
  var remoteHostAuth = document.getElementById("remoteHostAuth");
  var remoteHostKeyField = document.getElementById("remoteHostKeyField");
  var remoteHostPassField = document.getElementById("remoteHostPassField");
  var remoteHostKeyPath = document.getElementById("remoteHostKeyPath");
  var remoteHostPassword = document.getElementById("remoteHostPassword");
  var remoteHostNote = document.getElementById("remoteHostNote");
  var remoteCancelBtn = document.getElementById("remoteCancelBtn");
  var remoteInitBox = document.getElementById("remoteInitBox");
  var remoteInitTitle = document.getElementById("remoteInitTitle");
  var remoteInitPlanBtn = document.getElementById("remoteInitPlanBtn");
  var remoteInitPlanList = document.getElementById("remoteInitPlanList");
  var remoteInitConfirm = document.getElementById("remoteInitConfirm");
  var remoteInitRunBtn = document.getElementById("remoteInitRunBtn");
  var remoteInitSteps = document.getElementById("remoteInitSteps");
  var remoteRunHost = document.getElementById("remoteRunHost");
  var remoteRunDir = document.getElementById("remoteRunDir");
  var remoteRunCmd = document.getElementById("remoteRunCmd");
  var remoteRunBtn = document.getElementById("remoteRunBtn");
  var remoteRunSteps = document.getElementById("remoteRunSteps");

  // T15 省 token 引擎
  var compressStateEl = document.getElementById("compressState");
  // T29 设置页「智能体与模型」
  var agentCliState = document.getElementById("agentCliState");
  var agentCliRefreshBtn = document.getElementById("agentCliRefreshBtn");
  var agentCliList = document.getElementById("agentCliList");
  var agentProviderList = document.getElementById("agentProviderList");

  // T31 主界面常驻「智能体」区块 + 添加/编辑弹窗
  var agentSidebar = document.getElementById("agentSidebar");
  var agentSidebarToggle = document.getElementById("agentSidebarToggle");
  var agentSidebarBody = document.getElementById("agentSidebarBody");
  var agentCount = document.getElementById("agentCount");
  var agentAddBtn = document.getElementById("agentAddBtn");
  var agentSideList = document.getElementById("agentSideList");
  var chatAgentChip = document.getElementById("chatAgentChip");
  var agentAddOverlay = document.getElementById("agentAddOverlay");
  var agentAddModal = document.getElementById("agentAddModal");
  var agentAddCloseBtn = document.getElementById("agentAddCloseBtn");
  var agentCandidateList = document.getElementById("agentCandidateList");
  var agentManualToggle = document.getElementById("agentManualToggle");
  var agentManualForm = document.getElementById("agentManualForm");
  var agentManualName = document.getElementById("agentManualName");
  var agentManualCommand = document.getElementById("agentManualCommand");
  var agentManualProvider = document.getElementById("agentManualProvider");
  var agentManualModel = document.getElementById("agentManualModel");
  var agentManualKey = document.getElementById("agentManualKey");
  var agentManualError = document.getElementById("agentManualError");
  var agentManualSaveBtn = document.getElementById("agentManualSaveBtn");
  var agentManualCancelBtn = document.getElementById("agentManualCancelBtn");
  var agentEditOverlay = document.getElementById("agentEditOverlay");
  var agentEditModal = document.getElementById("agentEditModal");
  var agentEditCloseBtn = document.getElementById("agentEditCloseBtn");
  var agentEditSub = document.getElementById("agentEditSub");
  var agentEditName = document.getElementById("agentEditName");
  var agentEditColorSwatches = document.getElementById("agentEditColorSwatches");
  var agentEditColor = document.getElementById("agentEditColor");
  var agentEditColorResetBtn = document.getElementById("agentEditColorResetBtn");
  var agentEditColorValue = document.getElementById("agentEditColorValue");
  var agentEditHotkey = document.getElementById("agentEditHotkey");
  var agentEditHotkeyClearBtn = document.getElementById("agentEditHotkeyClearBtn");
  var agentEditProvider = document.getElementById("agentEditProvider");
  var agentEditModel = document.getElementById("agentEditModel");
  var agentEditKey = document.getElementById("agentEditKey");
  var agentEditKeyMasked = document.getElementById("agentEditKeyMasked");
  var agentEditTestBtn = document.getElementById("agentEditTestBtn");
  var agentEditDeleteBtn = document.getElementById("agentEditDeleteBtn");
  var agentEditSaveBtn = document.getElementById("agentEditSaveBtn");
  var agentEditCancelBtn = document.getElementById("agentEditCancelBtn");
  var agentEditTestResult = document.getElementById("agentEditTestResult");
  var agentEditError = document.getElementById("agentEditError");
  var agentEditMcpList = document.getElementById("agentEditMcpList");
  // T48 MCP 服务器设置与卡片
  var mcpStateEl = document.getElementById("mcpState");
  var mcpNewBtn = document.getElementById("mcpNewBtn");
  var mcpRefreshBtn = document.getElementById("mcpRefreshBtn");
  var mcpFormBox = document.getElementById("mcpFormBox");
  var mcpFormTitle = document.getElementById("mcpFormTitle");
  var mcpName = document.getElementById("mcpName");
  var mcpTransport = document.getElementById("mcpTransport");
  var mcpCommandField = document.getElementById("mcpCommandField");
  var mcpCommand = document.getElementById("mcpCommand");
  var mcpArgsField = document.getElementById("mcpArgsField");
  var mcpArgs = document.getElementById("mcpArgs");
  var mcpEnvField = document.getElementById("mcpEnvField");
  var mcpEnv = document.getElementById("mcpEnv");
  var mcpUrlField = document.getElementById("mcpUrlField");
  var mcpUrl = document.getElementById("mcpUrl");
  var mcpEnabled = document.getElementById("mcpEnabled");
  var mcpFormHint = document.getElementById("mcpFormHint");
  var mcpFormError = document.getElementById("mcpFormError");
  var mcpSaveBtn = document.getElementById("mcpSaveBtn");
  var mcpCancelBtn = document.getElementById("mcpCancelBtn");
  var mcpServerList = document.getElementById("mcpServerList");
  // T47 回复语音播报
  var AUTO_SPEAK_STORAGE_KEY = "ar-auto-speak-reply";
  var autoSpeakEnabled = document.getElementById("autoSpeakEnabled");
  var speechStateEl = document.getElementById("speechState");
  var compressEnabled = document.getElementById("compressEnabled");
  var compressStats = document.getElementById("compressStats");
  var taskCompress = document.getElementById("taskCompress");
  var taskCompressText = document.getElementById("taskCompressText");
  var taskRawBtn = document.getElementById("taskRawBtn");
  var taskCompressToggle = document.getElementById("taskCompressToggle");
  var rawModal = document.getElementById("rawModal");
  var rawCloseBtn = document.getElementById("rawCloseBtn");
  var rawMeta = document.getElementById("rawMeta");
  var rawPrevBtn = document.getElementById("rawPrevBtn");
  var rawNextBtn = document.getElementById("rawNextBtn");
  var rawPos = document.getElementById("rawPos");
  var rawText = document.getElementById("rawText");

  // T17 代码地图
  var panelMap = document.getElementById("panel-map");
  var mapDirInput = document.getElementById("mapDirInput");
  var mapBuildBtn = document.getElementById("mapBuildBtn");
  var mapSelect = document.getElementById("mapSelect");
  var mapProgress = document.getElementById("mapProgress");
  var mapProgressBar = document.getElementById("mapProgressBar");
  var mapProgressText = document.getElementById("mapProgressText");
  var mapHint = document.getElementById("mapHint");
  var mapSearchInput = document.getElementById("mapSearchInput");
  var mapSummary = document.getElementById("mapSummary");
  var mapReportBtn = document.getElementById("mapReportBtn");
  var mapCanvas = document.getElementById("mapCanvas");
  var mapCanvasWrap = document.getElementById("mapCanvasWrap");
  var mapEmpty = document.getElementById("mapEmpty");
  var mapDetailBody = document.getElementById("mapDetailBody");
  var mapBackBtn = document.getElementById("mapBackBtn");
  var mapReportModal = document.getElementById("mapReportModal");
  var mapReportCloseBtn = document.getElementById("mapReportCloseBtn");
  var mapReportText = document.getElementById("mapReportText");

  // T18 自动化
  var automationOpenBtn = document.getElementById("automationOpenBtn");
  var panelAutomation = document.getElementById("panel-automation");
  var automationBackBtn = document.getElementById("automationBackBtn");
  var autoNewJobBtn = document.getElementById("autoNewJobBtn");
  var autoJobForm = document.getElementById("autoJobForm");
  var autoJobId = document.getElementById("autoJobId");
  var autoJobName = document.getElementById("autoJobName");
  var autoJobDir = document.getElementById("autoJobDir");
  var autoJobPrompt = document.getElementById("autoJobPrompt");
  var autoJobCli = document.getElementById("autoJobCli");
  var autoJobVoice = document.getElementById("autoJobVoice");
  var autoJobTrigger = document.getElementById("autoJobTrigger");
  var autoJobRuleField = document.getElementById("autoJobRuleField");
  var autoJobRule = document.getElementById("autoJobRule");
  var autoRulePreview = document.getElementById("autoRulePreview");
  var autoJobEventFields = document.getElementById("autoJobEventFields");
  var autoWatchField = document.getElementById("autoWatchField");
  var autoJobWatchDir = document.getElementById("autoJobWatchDir");
  var autoExtField = document.getElementById("autoExtField");
  var autoJobExt = document.getElementById("autoJobExt");
  var autoDebounceField = document.getElementById("autoDebounceField");
  var autoJobDebounce = document.getElementById("autoJobDebounce");
  var autoTokenField = document.getElementById("autoTokenField");
  var autoJobToken = document.getElementById("autoJobToken");
  var autoJobMemory = document.getElementById("autoJobMemory");
  var autoJobEnabled = document.getElementById("autoJobEnabled");
  var autoJobCancelBtn = document.getElementById("autoJobCancelBtn");
  var autoJobList = document.getElementById("autoJobList");
  var tplNewBtn = document.getElementById("tplNewBtn");
  var tplForm = document.getElementById("tplForm");
  var tplId = document.getElementById("tplId");
  var tplName = document.getElementById("tplName");
  var tplDesc = document.getElementById("tplDesc");
  var tplDir = document.getElementById("tplDir");
  var tplPrompt = document.getElementById("tplPrompt");
  var tplCli = document.getElementById("tplCli");
  var tplVoice = document.getElementById("tplVoice");
  var tplMemory = document.getElementById("tplMemory");
  var tplEnabled = document.getElementById("tplEnabled");
  var tplCancelBtn = document.getElementById("tplCancelBtn");
  var tplList = document.getElementById("tplList");
  var memoryScopeGlobal = document.getElementById("memoryScopeGlobal");
  var memoryScopeProject = document.getElementById("memoryScopeProject");
  var memoryProjectField = document.getElementById("memoryProjectField");
  var memoryProjectDir = document.getElementById("memoryProjectDir");
  var memoryUpdated = document.getElementById("memoryUpdated");
  var memoryText = document.getElementById("memoryText");
  var memorySaveBtn = document.getElementById("memorySaveBtn");
  var memoryClearBtn = document.getElementById("memoryClearBtn");
  var memoryReloadBtn = document.getElementById("memoryReloadBtn");

  // T19a 工作区（文件树 + 预览）
  var filesOpenBtn = document.getElementById("filesOpenBtn");
  var panelFiles = document.getElementById("panel-files");
  var filesBackBtn = document.getElementById("filesBackBtn");
  var fileTreeDir = document.getElementById("fileTreeDir");
  var fileTreeLoadBtn = document.getElementById("fileTreeLoadBtn");
  var fileTreeRefreshBtn = document.getElementById("fileTreeRefreshBtn");
  var fileTree = document.getElementById("fileTree");
  var fileTreeSummary = document.getElementById("fileTreeSummary");
  var fileTabs = document.getElementById("fileTabs");
  var filePreviewToolbar = document.getElementById("filePreviewToolbar");
  var filePreviewName = document.getElementById("filePreviewName");
  var filePreviewMeta = document.getElementById("filePreviewMeta");
  var fileOpenBrowserBtn = document.getElementById("fileOpenBrowserBtn");
  var filePreview = document.getElementById("filePreview");

  // T28 转换与 PDF 编辑
  var convertOpenBtn = document.getElementById("convertOpenBtn");
  var panelConvert = document.getElementById("panel-convert");
  var convertBackBtn = document.getElementById("convertBackBtn");
  var convertPickFilesBtn = document.getElementById("convertPickFilesBtn");
  var convertRefreshEnginesBtn = document.getElementById("convertRefreshEnginesBtn");
  var convertEngineState = document.getElementById("convertEngineState");
  var convertEngineList = document.getElementById("convertEngineList");
  var convertJobsRefreshBtn = document.getElementById("convertJobsRefreshBtn");
  var convertJobsList = document.getElementById("convertJobsList");
  var convertModal = document.getElementById("convertModal");
  var convertModalCloseBtn = document.getElementById("convertModalCloseBtn");
  var convertFiles = document.getElementById("convertFiles");
  var convertOp = document.getElementById("convertOp");
  var convertTarget = document.getElementById("convertTarget");
  var convertQuality = document.getElementById("convertQuality");
  var convertDpi = document.getElementById("convertDpi");
  var convertPages = document.getElementById("convertPages");
  var convertAngle = document.getElementById("convertAngle");
  var convertOutDir = document.getElementById("convertOutDir");
  var convertWatermarkField = document.getElementById("convertWatermarkField");
  var convertWatermarkText = document.getElementById("convertWatermarkText");
  var convertPasswordField = document.getElementById("convertPasswordField");
  var convertPassword = document.getElementById("convertPassword");
  var convertHint = document.getElementById("convertHint");
  var convertProgress = document.getElementById("convertProgress");
  var convertProgressText = document.getElementById("convertProgressText");
  var convertProgressPct = document.getElementById("convertProgressPct");
  var convertProgressBar = document.getElementById("convertProgressBar");
  var convertResults = document.getElementById("convertResults");
  // T23「看懂它」
  var understandOpenBtn = document.getElementById("understandOpenBtn");
  var panelUnderstand = document.getElementById("panel-understand");
  var understandBackBtn = document.getElementById("understandBackBtn");
  var understandTarget = document.getElementById("understandTarget");
  var understandAuth = document.getElementById("understandAuth");
  var understandRunBtn = document.getElementById("understandRunBtn");
  var understandStatus = document.getElementById("understandStatus");
  var understandError = document.getElementById("understandError");
  var understandResults = document.getElementById("understandResults");
  var understandStats = document.getElementById("understandStats");
  var understandSummary = document.getElementById("understandSummary");
  var understandConclusions = document.getElementById("understandConclusions");
  var understandDetails = document.getElementById("understandDetails");
  var understandTabOverview = document.getElementById("understandTabOverview");
  var understandTabEvidence = document.getElementById("understandTabEvidence");
  var understandTabUnknown = document.getElementById("understandTabUnknown");
  // T51 插件库
  var panelPlugins = document.getElementById("panel-plugins");
  var pluginsRefreshBtn = document.getElementById("pluginsRefreshBtn");
  var pluginsBackBtn = document.getElementById("pluginsBackBtn");
  var pluginInstallSource = document.getElementById("pluginInstallSource");
  var pluginInstallBtn = document.getElementById("pluginInstallBtn");
  var pluginInstallError = document.getElementById("pluginInstallError");
  var pluginCount = document.getElementById("pluginCount");
  var pluginList = document.getElementById("pluginList");
  var pluginSourceUrl = document.getElementById("pluginSourceUrl");
  var pluginSourceAddBtn = document.getElementById("pluginSourceAddBtn");
  var pluginSourceError = document.getElementById("pluginSourceError");
  var pluginSourceList = document.getElementById("pluginSourceList");
  var pluginSourcesRefreshBtn = document.getElementById("pluginSourcesRefreshBtn");
  var pluginSourceSearch = document.getElementById("pluginSourceSearch");
  var pluginSourcePlugins = document.getElementById("pluginSourcePlugins");
  var pluginConfirmOverlay = document.getElementById("pluginConfirmOverlay");
  var pluginConfirmDetail = document.getElementById("pluginConfirmDetail");
  var pluginConfirmError = document.getElementById("pluginConfirmError");
  var pluginConfirmCloseBtn = document.getElementById("pluginConfirmCloseBtn");
  var pluginConfirmCancelBtn = document.getElementById("pluginConfirmCancelBtn");
  var pluginConfirmInstallBtn = document.getElementById("pluginConfirmInstallBtn");
  var convertStartBtn = document.getElementById("convertStartBtn");
  var convertCancelBtn = document.getElementById("convertCancelBtn");
  var convertFileInput = document.getElementById("convertFileInput");
  var fileCtxMenu = document.getElementById("fileCtxMenu");
  var fileCtxConvertBtn = document.getElementById("fileCtxConvertBtn");

  // T19a 内置浏览器与设计模式
  var browserOpenBtn = document.getElementById("browserOpenBtn");
  var panelBrowser = document.getElementById("panel-browser");
  var browserBackBtn = document.getElementById("browserBackBtn");
  var browserNavBackBtn = document.getElementById("browserNavBackBtn");
  var browserNavForwardBtn = document.getElementById("browserNavForwardBtn");
  var browserNavReloadBtn = document.getElementById("browserNavReloadBtn");
  var browserUrlInput = document.getElementById("browserUrlInput");
  var browserGoBtn = document.getElementById("browserGoBtn");
  var browserExternalBtn = document.getElementById("browserExternalBtn");
  var browserDesignBtn = document.getElementById("browserDesignBtn");
  var browserHint = document.getElementById("browserHint");
  var browserFrame = document.getElementById("browserFrame");
  var designSelector = document.getElementById("designSelector");
  var designHtml = document.getElementById("designHtml");
  var designStyles = document.getElementById("designStyles");
  var designCopyBtn = document.getElementById("designCopyBtn");
  var designNote = document.getElementById("designNote");

  // T19b 分屏、快捷键与命令面板
  var splitToggleBtn = document.getElementById("splitToggleBtn");
  var shortcutsBtn = document.getElementById("shortcutsBtn");
  // T41 亮色 / 暗色主题切换
  var THEME_STORAGE_KEY = "ar-theme";
  var themeToggleBtn = document.getElementById("themeToggleBtn");
  // 设置页里的同一个开关（窄屏时顶栏按钮会被隐藏）
  var themeSettingsBtn = document.getElementById("themeSettingsBtn");
  var themeState = document.getElementById("themeState");
  var shortcutsModal = document.getElementById("shortcutsModal");
  var shortcutsCloseBtn = document.getElementById("shortcutsCloseBtn");
  var shortcutList = document.getElementById("shortcutList");
  var shortcutAgentList = document.getElementById("shortcutAgentList");
  var commandPaletteModal = document.getElementById("commandPaletteModal");
  var commandPaletteInput = document.getElementById("commandPaletteInput");
  var commandPaletteList = document.getElementById("commandPaletteList");
  var splitRoot = document.getElementById("splitRoot");
  var splitPaneLeft = document.getElementById("splitPaneLeft");
  var splitPaneRight = document.getElementById("splitPaneRight");
  var splitBodyLeft = document.getElementById("splitBodyLeft");
  var splitBodyRight = document.getElementById("splitBodyRight");
  var splitTabsLeft = document.getElementById("splitTabsLeft");
  var splitTabsRight = document.getElementById("splitTabsRight");
  var splitDivider = document.getElementById("splitDivider");

  // T19b 语音输入与高危确认
  var voiceMicBtn = document.getElementById("voiceMicBtn");
  var voiceMessage = document.getElementById("voiceMessage");
  var dangerConfirmModal = document.getElementById("dangerConfirmModal");
  var dangerConfirmTitle = document.getElementById("dangerConfirmTitle");
  var dangerConfirmHint = document.getElementById("dangerConfirmHint");
  var dangerConfirmCommand = document.getElementById("dangerConfirmCommand");
  var dangerConfirmOkBtn = document.getElementById("dangerConfirmOkBtn");
  var dangerConfirmCancelBtn = document.getElementById("dangerConfirmCancelBtn");

  // T19b 手机（安卓模拟器）
  var phoneOpenBtn = document.getElementById("phoneOpenBtn");
  var panelPhone = document.getElementById("panel-phone");
  var phoneBackBtn = document.getElementById("phoneBackBtn");
  var phoneStatus = document.getElementById("phoneStatus");
  var phoneDeviceSelect = document.getElementById("phoneDeviceSelect");
  var phoneRefreshBtn = document.getElementById("phoneRefreshBtn");
  var phonePauseBtn = document.getElementById("phonePauseBtn");
  var phoneEmulators = document.getElementById("phoneEmulators");
  var phoneScreenWrap = document.getElementById("phoneScreenWrap");
  var phoneScreenImg = document.getElementById("phoneScreenImg");
  var phoneScreenEmpty = document.getElementById("phoneScreenEmpty");
  var phoneKeyBackBtn = document.getElementById("phoneKeyBackBtn");
  var phoneKeyHomeBtn = document.getElementById("phoneKeyHomeBtn");
  var phoneKeyAppSwitchBtn = document.getElementById("phoneKeyAppSwitchBtn");

  // T19b 电脑操作
  var computerOpenBtn = document.getElementById("computerOpenBtn");
  var panelComputer = document.getElementById("panel-computer");
  var computerBackBtn = document.getElementById("computerBackBtn");
  var computerStatus = document.getElementById("computerStatus");
  var computerConfirmToggle = document.getElementById("computerConfirmToggle");
  var computerRefreshBtn = document.getElementById("computerRefreshBtn");
  var computerStopBtn = document.getElementById("computerStopBtn");
  var computerHint = document.getElementById("computerHint");
  var computerTaskList = document.getElementById("computerTaskList");
  var computerSelectedTask = document.getElementById("computerSelectedTask");
  var computerSteps = document.getElementById("computerSteps");

  var toastTimer = null;
  var taskPollBusy = false;
  var overviewBusy = false;
  var agentRowEls = {};

  var state = {
    sessions: [],
    activeId: null,
    messages: [],
    pending: [],
    sending: false,
    view: "chat",
    task: null,
    steps: [],
    expandedSteps: {},
    overviewTasks: [],
    // T44：任务总览里就地展开的任务 id 集合、详情缓存与标注编辑状态
    expandedTaskIds: {},
    taskDetailCache: {},
    taskDetailLoading: {},
    taskDetailError: {},
    noteEditing: null,
    pendingDeleteTaskId: null,
    taskPinnedId: null,
    lastOverviewAt: 0,
    review: null,
    reviewTaskId: null,
    reviewLoadingId: null,
    reviewFailedId: null,
    reviewSeq: 0,
    reviewCollapsed: {},
    reviewPendingNote: null,
    reviewDraftOpen: false,
    gitRemotes: [],
    gitActiveRemoteId: null,
    gitIssues: [],
    gitIssuesFor: null,
    gitIssueLoading: false,
    gitIssueError: "",
    gitTaskId: null,
    gitPrOpen: false,
    gitCi: null,
    gitBusy: false,
    lastMessagesPollAt: 0,
    messagesSig: "",
    // T47：当前聊天记录属于哪个会话（切会话/首次加载不触发自动播报）
    messagesSessionId: "",
    // T47：回复语音播报状态（播放中消息 id、原文、自动播报开关、轮询时间）
    speak: {
      auto: false,
      playingId: "",
      playingText: "",
      busy: false,
      lastPollAt: 0
    },
    stats: {
      sessionId: "",
      data: null,
      open: false,
      loading: false,
      seq: 0
    },
    mobile: {
      enabled: false,
      port: null,
      addresses: [],
      urls: [],
      url: "",
      pairing_code: "",
      expires_at: 0,
      ttl_seconds: 300,
      pairing_expired: false,
      qr_svg: "",
      devices: []
    },
    notifyTargets: [],
    notifyRecords: [],
    notifyBusy: false,
    remoteHosts: [],
    remoteStatus: {},
    remoteInitHostId: null,
    remoteInitPlan: [],
    remoteInitSteps: [],
    remoteRunSteps: [],
    remoteBusy: false,
    mobileBusy: false,
    lastMobilePollAt: 0,
    compress: {
      enabled: true,
      stats: null,
      busy: false
    },
    agent: {
      cli: { current: "", items: [] },
      providers: { current: "", items: [] }
    },
    agents: {
      items: [],
      defaultId: "",
      candidates: [],
      editingId: "",
      editColor: "",
      editHotkey: "",
      editHotkeyRecording: false,
      editMcpIds: [],
      hotkeyBusy: false,
      lastAt: 0,
      busy: false,
      loaded: false,
      loadSeq: 0
    },
    mcp: {
      servers: [],
      loaded: false,
      editingId: ""
    },
    // T51 插件库状态：已装插件、插件源、拉取到的源内插件、待确认安装的预览
    plugins: {
      items: [],
      loaded: false,
      sources: [],
      sourcesLoaded: false,
      catalog: [],
      pending: null
    },
    sessionAgents: {},
    // T33 群聊前端状态
    agentFilter: "",
    groupWork: {},
    groupStepExpanded: {},
    groupCreating: false,
    groupMention: {
      open: false,
      items: [],
      activeIndex: 0,
      query: "",
      start: 0
    },
    voice: {
      level: "normal",
      levels: [],
      busy: false
    },
    raw: {
      items: [],
      index: 0,
      loading: false
    },
    map: {
      graph: null,
      mapId: "",
      maps: [],
      listLoaded: false,
      building: false,
      pollTimer: null,
      selectedId: null,
      matchIds: {},
      hoverId: null,
      nodeById: {},
      view: { scale: 1, tx: 60, ty: 60 },
      dragging: false,
      dragMoved: false,
      lastX: 0,
      lastY: 0
    },
    automation: {
      jobs: [],
      templates: [],
      selectedTemplateId: "",
      memoryScope: "global",
      memoryProjectDir: "",
      memoryInfo: null,
      ruleSeq: 0,
      ruleTimer: null
    },
    files: {
      rootDir: "",
      sessionId: "",
      children: {},
      expanded: {},
      tabs: [],
      activePath: "",
      requestSeq: 0
    },
    convert: {
      formats: null,
      formatsPromise: null,
      jobs: [],
      modalFiles: [],
      pollTimer: null,
      pollJobId: "",
      ctxPath: "",
      ctxName: ""
    },
    understand: {
      report: null,
      activeTab: "overview",
      busy: false
    },
    browser: {
      hasPage: false,
      target: null,
      localPath: "",
      url: "",
      sameOrigin: false,
      history: [],
      index: -1,
      designMode: false,
      designScript: "",
      selected: null
    },
    autoScroll: true,
    split: {
      enabled: false,
      ratio: 50,
      left: "chat",
      right: "files",
      focus: "left",
      dragging: false
    },
    shortcuts: {
      loaded: false,
      shortcuts: [],
      palette: []
    },
    palette: {
      open: false,
      items: [],
      activeIndex: 0
    },
    speech: {
      mode: "",
      recognition: null,
      recorder: null,
      stream: null,
      chunks: [],
      busy: false,
      abortRecorder: false
    },
    phone: {
      devices: [],
      emulators: [],
      serial: "",
      paused: false,
      busy: false,
      loadingDevices: false,
      lastAt: 0,
      screenUrl: "",
      ok: false,
      message: "",
      adbPath: ""
    },
    computer: {
      tasks: [],
      steps: [],
      selectedId: "",
      confirmEnabled: true,
      patterns: [],
      loading: false,
      lastAt: 0,
      pendingConfirm: null
    },
    danger: {
      taskId: "",
      command: "",
      busy: false
    }
  };

  // ---------- 小工具 ----------

  function findSession(id) {
    for (var i = 0; i < state.sessions.length; i += 1) {
      if (state.sessions[i].id === id) {
        return state.sessions[i];
      }
    }
    return null;
  }

  function activeSession() {
    return state.activeId ? findSession(state.activeId) : null;
  }

  function readStoredId() {
    try {
      return window.localStorage.getItem(STORAGE_KEY) || null;
    } catch (e) {
      return null;
    }
  }

  function saveActiveId(id) {
    try {
      if (id) {
        window.localStorage.setItem(STORAGE_KEY, id);
      } else {
        window.localStorage.removeItem(STORAGE_KEY);
      }
    } catch (e) {
      /* 隐私模式下 localStorage 不可用，忽略即可 */
    }
  }

  function pad2(n) {
    return String(n).padStart(2, "0");
  }

  function formatTime(ms) {
    if (!ms) {
      return "";
    }
    var d = new Date(ms);
    if (isNaN(d.getTime())) {
      return "";
    }
    var now = new Date();
    var sameDay = d.getFullYear() === now.getFullYear() &&
      d.getMonth() === now.getMonth() &&
      d.getDate() === now.getDate();
    if (sameDay) {
      return pad2(d.getHours()) + ":" + pad2(d.getMinutes());
    }
    return (d.getMonth() + 1) + "/" + d.getDate();
  }

  function formatSize(bytes) {
    var n = Number(bytes) || 0;
    if (n < 1024) {
      return n + " B";
    }
    if (n < 1024 * 1024) {
      return (n / 1024).toFixed(1) + " KB";
    }
    return (n / (1024 * 1024)).toFixed(1) + " MB";
  }

  function toast(text) {
    toastEl.textContent = text;
    toastEl.classList.add("show");
    if (toastTimer) {
      window.clearTimeout(toastTimer);
    }
    toastTimer = window.setTimeout(function () {
      toastEl.classList.remove("show");
    }, 1900);
  }

  function makeEl(tag, className, text) {
    var el = document.createElement(tag);
    if (className) {
      el.className = className;
    }
    if (typeof text === "string") {
      el.textContent = text;
    }
    return el;
  }

  // ---------- 后端接口 ----------

  function api(path, options) {
    if (typeof window.fetch !== "function") {
      return Promise.reject(new Error("当前浏览器不支持 fetch"));
    }
    return window.fetch(path, options || {}).then(function (res) {
      return res.text().then(function (text) {
        var data = {};
        if (text) {
          try {
            data = JSON.parse(text);
          } catch (e) {
            data = {};
          }
        }
        if (!res.ok) {
          var msg = data && data.error ? data.error : ("请求失败（" + res.status + "）");
          throw new Error(msg);
        }
        return data;
      });
    });
  }

  function apiJson(path, method, payload) {
    return api(path, {
      method: method,
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload || {})
    });
  }

  function updateSessionLocal(session) {
    if (!session || !session.id) {
      return;
    }
    var existing = findSession(session.id);
    if (!existing) {
      state.sessions.unshift(session);
      return;
    }
    existing.title = session.title;
    existing.created_at = session.created_at;
    existing.updated_at = session.updated_at;
    if (typeof session.preview === "string") {
      existing.preview = session.preview;
    }
    if (typeof session.message_count === "number") {
      existing.message_count = session.message_count;
    }
    if (typeof session.kind === "string") {
      existing.kind = session.kind;
    }
    if (Array.isArray(session.members)) {
      existing.members = session.members.slice();
    }
  }

  // ---------- 渲染 ----------

  function pickActiveId() {
    if (state.activeId && findSession(state.activeId)) {
      return state.activeId;
    }
    var stored = readStoredId();
    if (stored && findSession(stored)) {
      return stored;
    }
    return state.sessions.length ? state.sessions[0].id : null;
  }

  function renderSessions() {
    var query = searchInput.value.trim().toLowerCase();
    var filterId = state.agentFilter || "";
    if (sessionFilterClearBtn) {
      sessionFilterClearBtn.hidden = !filterId;
    }
    sessionList.textContent = "";

    var visible = state.sessions.filter(function (s) {
      if (filterId) {
        if (s.kind === "group") {
          if (!Array.isArray(s.members) || s.members.indexOf(filterId) === -1) {
            return false;
          }
        } else if (agentForSession(s.id) !== filterId) {
          return false;
        }
      }
      if (!query) {
        return true;
      }
      var title = (s.title || "新会话").toLowerCase();
      var preview = (s.preview || "").toLowerCase();
      return title.indexOf(query) !== -1 || preview.indexOf(query) !== -1;
    });

    // 群聊置顶：群聊排在全部单聊前面，其余保持原顺序
    visible.sort(function (a, b) {
      var ga = a.kind === "group" ? 0 : 1;
      var gb = b.kind === "group" ? 0 : 1;
      return ga - gb;
    });

    if (visible.length === 0) {
      var emptyText = query
        ? "没有找到匹配的会话"
        : (filterId ? "这个智能体还没有单聊或群聊" : "还没有会话，点击「新建」开始");
      sessionList.appendChild(makeEl("li", "empty-state", emptyText));
    }

    visible.forEach(function (session) {
      var frag = sessionItemTemplate.content.cloneNode(true);
      var li = frag.querySelector(".conv-item");
      li.dataset.id = session.id;
      if (session.kind === "group") {
        li.classList.add("is-group");
      }
      if (session.id === state.activeId) {
        li.classList.add("active");
      }
      li.querySelector(".conv-title").textContent = session.title || "新会话";
      var kindEl = li.querySelector(".conv-kind");
      if (kindEl) {
        if (session.kind === "group") {
          var memberCount = Array.isArray(session.members) ? session.members.length : 0;
          kindEl.hidden = false;
          kindEl.textContent = "群 · " + memberCount + " 人";
        } else {
          kindEl.hidden = true;
          kindEl.textContent = "";
        }
      }
      li.querySelector(".conv-time").textContent = formatTime(session.updated_at);
      var summary = session.preview || "";
      if (!summary) {
        summary = session.message_count ? ("共 " + session.message_count + " 条消息") : "还没有消息";
      }
      li.querySelector(".conv-sum").textContent = summary;
      sessionList.appendChild(frag);
    });

    sessionCount.textContent = String(state.sessions.length);
  }

  // ---------- T33 群聊：颜色头像、成员状态、工作过程 ----------

  var GROUP_AGENT_PALETTE = [
    { bg: "rgba(127,240,171,.16)", fg: "#9fe6bb", border: "rgba(127,240,171,.35)" },
    { bg: "rgba(143,183,232,.18)", fg: "#b4d0f5", border: "rgba(143,183,232,.42)" },
    { bg: "rgba(255,210,63,.16)", fg: "#f0d98a", border: "rgba(255,210,63,.36)" },
    { bg: "rgba(216,143,232,.17)", fg: "#e3b7f0", border: "rgba(216,143,232,.4)" },
    { bg: "rgba(255,153,102,.17)", fg: "#ffc0a0", border: "rgba(255,153,102,.4)" },
    { bg: "rgba(120,200,220,.17)", fg: "#a6dfea", border: "rgba(120,200,220,.4)" }
  ];

  // T45：回复颜色预设色块（红 / 橙 / 黄 / 绿 / 青 / 蓝 / 紫 / 粉）
  var AGENT_REPLY_COLOR_PRESETS = [
    "#ff8a8a",
    "#ffb86b",
    "#ffd23f",
    "#7ff0ab",
    "#67e8f9",
    "#8fb7e8",
    "#c4a7ff",
    "#ff9ecd"
  ];

  // T45：把智能体的回复颜色写到元素 CSS 变量上（亮色主题由 CSS 换成压暗后的 --agent-reply-color-light）
  function applyAgentReplyColor(el, color, colorLight) {
    if (!el) {
      return;
    }
    if (color) {
      el.classList.add("has-agent-color");
      el.style.setProperty("--agent-reply-color", color);
      el.style.setProperty("--agent-reply-color-light", colorLight || color);
    } else {
      el.classList.remove("has-agent-color");
      el.style.removeProperty("--agent-reply-color");
      el.style.removeProperty("--agent-reply-color-light");
    }
  }

  function agentReplyColorsFor(agentId, agentName) {
    var agent = agentId ? findAgent(String(agentId)) : null;
    if (!agent && agentName) {
      var foundId = findAgentIdByName(agentName);
      if (foundId) {
        agent = findAgent(foundId);
      }
    }
    if (!agent || !agent.color) {
      return null;
    }
    return { color: agent.color, light: agent.color_light || agent.color };
  }

  function agentColorFor(key) {
    var text = String(key || "");
    var hash = 0;
    for (var i = 0; i < text.length; i += 1) {
      hash = ((hash * 31) + text.charCodeAt(i)) >>> 0;
    }
    return GROUP_AGENT_PALETTE[hash % GROUP_AGENT_PALETTE.length];
  }

  function agentInitial(name) {
    var text = String(name || "").trim();
    return text ? text.slice(0, 1) : "?";
  }

  function makeAgentAvatar(agentId, agentName, extraClass) {
    var av = makeEl("span", "agent-avatar" + (extraClass ? " " + extraClass : ""), agentInitial(agentName));
    var color = agentColorFor(agentId || agentName);
    av.style.background = color.bg;
    av.style.color = color.fg;
    av.style.borderColor = color.border;
    return av;
  }

  function findAgentIdByName(name) {
    var target = String(name || "").trim();
    if (!target) {
      return "";
    }
    var items = state.agents.items || [];
    for (var i = 0; i < items.length; i += 1) {
      if (items[i] && String(items[i].name || "").trim() === target) {
        return items[i].id || "";
      }
    }
    return "";
  }

  function ensureGroupWork(taskId, info) {
    var tid = String(taskId || "");
    if (!tid) {
      return null;
    }
    var entry = state.groupWork[tid];
    if (!entry) {
      entry = {
        taskId: tid,
        sessionId: "",
        agentId: "",
        agentName: "",
        status: "queued",
        steps: [],
        diff: {},
        diffOpen: true,
        diffFilesOpen: {},
        task: null,
        active: false,
        loaded: false,
        loading: false,
        expanded: false,
        touched: false,
        lastAt: 0,
        startedAt: 0,
        error: ""
      };
      state.groupWork[tid] = entry;
    }
    if (info) {
      Object.keys(info).forEach(function (key) {
        if (info[key] !== undefined) {
          entry[key] = info[key];
        }
      });
    }
    return entry;
  }

  function groupWorkDisplayName(work) {
    if (!work) {
      return "助手";
    }
    var agent = work.agentId ? findAgent(work.agentId) : null;
    if (agent && agent.name) {
      return agent.name;
    }
    return work.agentName || work.agentId || "助手";
  }

  function activeGroupWorkForSession(sid) {
    var list = [];
    Object.keys(state.groupWork).forEach(function (tid) {
      var work = state.groupWork[tid];
      if (work && work.sessionId === sid && work.active) {
        list.push(work);
      }
    });
    list.sort(function (a, b) {
      return (a.startedAt || 0) - (b.startedAt || 0);
    });
    return list;
  }

  function activeGroupWorkForAgent(sid, agentId) {
    var found = null;
    Object.keys(state.groupWork).forEach(function (tid) {
      var work = state.groupWork[tid];
      if (work && work.sessionId === sid && work.active && work.agentId === agentId) {
        if (!found || (work.startedAt || 0) >= (found.startedAt || 0)) {
          found = work;
        }
      }
    });
    return found;
  }

  function groupMemberStatus(agent, work) {
    if (work) {
      var stepNo = work.steps && work.steps.length ? work.steps.length : 1;
      return { text: "工作中 · 第" + stepNo + "步", cls: "is-running" };
    }
    if (!agent) {
      return { text: "找不到成员", cls: "is-missing" };
    }
    var st = agent.status || "";
    if (st === "no_cli") {
      return { text: "没装 CLI", cls: "is-missing" };
    }
    if (st === "no_key") {
      return { text: "没配 Key", cls: "is-missing" };
    }
    if (st === "running") {
      return { text: "工作中", cls: "is-running" };
    }
    return { text: "空闲", cls: "is-idle" };
  }

  function renderGroupMemberBar() {
    if (!groupMemberBar) {
      return;
    }
    var session = activeSession();
    if (!session || session.kind !== "group") {
      groupMemberBar.hidden = true;
      groupMemberBar.textContent = "";
      return;
    }
    groupMemberBar.hidden = false;
    groupMemberBar.textContent = "";
    var members = Array.isArray(session.members) ? session.members : [];
    if (!members.length) {
      groupMemberBar.appendChild(makeEl("span", "group-member-empty", "群里还没有成员"));
      return;
    }
    members.forEach(function (mid) {
      var agent = findAgent(mid);
      var work = activeGroupWorkForAgent(session.id, mid);
      var name = agent ? (agent.name || mid) : "";
      if (!name && work) {
        name = work.agentName || "";
      }
      if (!name) {
        for (var i = state.messages.length - 1; i >= 0; i -= 1) {
          var msg = state.messages[i];
          var meta = msg && msg.meta && typeof msg.meta === "object" ? msg.meta : {};
          if (msg && msg.role === "assistant" && (meta.agent_id === mid || msg.agent_id === mid)) {
            name = msg.agent_name || meta.agent_name || "";
            if (name) {
              break;
            }
          }
        }
      }
      if (!name) {
        if (!agent) {
          // 智能体已被删除：不在成员状态条里留一条红色「找不到成员」
          return;
        }
        name = mid || "未命名成员";
      }
      var info = groupMemberStatus(agent, work);
      var pill = makeEl("span", "group-member");
      pill.dataset.agentId = mid;
      if (agent) {
        pill.title = agent.model ? ("模型：" + agent.model) : "";
        applyAgentReplyColor(pill, agent.color || "", agent.color_light || agent.color || "");
      }
      pill.appendChild(makeEl("span", "group-member-dot " + info.cls));
      pill.appendChild(makeEl("span", "group-member-name", name));
      pill.appendChild(makeEl("span", "group-member-status " + info.cls, info.text));
      groupMemberBar.appendChild(pill);
    });
  }

  function stepStatusInfo(status) {
    if (status === "done") {
      return { text: "完成", cls: "is-done" };
    }
    if (status === "error" || status === "failed" || status === "timeout") {
      return { text: "失败", cls: "is-error" };
    }
    if (status === "stopped" || status === "cancelled" || status === "interrupted") {
      return { text: "已停止", cls: "is-stopped" };
    }
    return { text: "执行中", cls: "is-running" };
  }

  function stepToolName(step) {
    var tool = step && step.tool ? String(step.tool).trim() : "";
    return tool || "步骤";
  }

  function stepArgPreview(step) {
    var tool = step && step.tool ? String(step.tool).trim() : "";
    var detail = step && step.detail ? String(step.detail) : "";
    if (tool === "Bash" && detail.length > 60) {
      return detail.slice(0, 60) + "…";
    }
    return detail;
  }

  function buildStepItem(step, index, stepKey, expanded) {
    var status = step.status || "running";
    var statusInfo = stepStatusInfo(status);
    var li = makeEl("li", "step");
    if (status === "running") {
      li.classList.add("is-active");
    } else if (status === "done") {
      li.classList.add("is-done");
    } else if (status === "error") {
      li.classList.add("is-error");
    } else if (status === "stopped") {
      li.classList.add("is-stopped");
    }
    if (expanded) {
      li.classList.add("is-expanded");
    }
    li.dataset.stepKey = stepKey;

    var head = makeEl("button", "step-head");
    head.type = "button";
    head.appendChild(makeEl("span", "step-num", String(index + 1)));

    var content = makeEl("div", "step-content");
    var line = makeEl("div", "step-line");
    line.appendChild(makeEl("span", "step-tool", stepToolName(step)));
    line.appendChild(makeEl("span", "step-arg", stepArgPreview(step)));
    line.appendChild(makeEl("span", "step-status " + statusInfo.cls, statusInfo.text));
    line.appendChild(makeEl("span", "step-chev", "▸"));
    content.appendChild(line);
    head.appendChild(content);
    li.appendChild(head);

    var summary = makeEl("div", "step-summary");
    var inputText = step.input_text ? String(step.input_text) : "";
    var outputText = step.output_text ? String(step.output_text) : "";
    if (!inputText && step.detail) {
      inputText = String(step.detail);
    }
    if (!outputText && step.summary) {
      outputText = String(step.summary);
    }
    if (!inputText && !outputText) {
      // 没有输入/输出也保留节点，展开时显示占位文字
      summary.appendChild(makeEl(
        "div",
        "step-plain",
        status === "running" ? "还在执行…" : "（没有输入/输出记录）"
      ));
    } else {
      if (inputText) {
        summary.appendChild(makeEl("div", "step-io-label", "输入"));
        summary.appendChild(makeEl("pre", "step-code", inputText));
      }
      if (outputText) {
        summary.appendChild(makeEl("div", "step-io-label", "输出"));
        summary.appendChild(makeEl("pre", "step-code", outputText));
      }
    }
    li.appendChild(summary);
    return li;
  }

  function renderGroupWorkBlock(container, work) {
    if (!groupWorkTemplate || !work) {
      return;
    }
    var frag = groupWorkTemplate.content.cloneNode(true);
    var box = frag.querySelector(".group-work");
    var toggle = frag.querySelector(".group-work-toggle");
    var caret = frag.querySelector(".group-work-caret");
    var label = frag.querySelector(".group-work-label");
    var empty = frag.querySelector(".group-work-empty");
    var list = frag.querySelector(".group-work-steps");
    var expanded = !!work.expanded;
    if (expanded) {
      box.classList.add("is-expanded");
    }
    if (caret) {
      caret.textContent = expanded ? "▾" : "▸";
    }
    if (toggle) {
      toggle.dataset.taskId = work.taskId;
      toggle.setAttribute("aria-expanded", expanded ? "true" : "false");
    }
    var countText = work.loaded
      ? ("工作过程 · " + (work.steps ? work.steps.length : 0) + " 步")
      : "工作过程 · 读取中";
    if (label) {
      label.textContent = countText;
    }
    if (!expanded) {
      if (empty) {
        empty.hidden = true;
      }
      if (list) {
        list.hidden = true;
      }
    } else {
      if (list) {
        list.hidden = false;
      }
      if (!work.loaded) {
        if (empty) {
          empty.hidden = false;
          empty.textContent = "正在读取步骤…";
        }
      } else if (!work.steps || !work.steps.length) {
        if (empty) {
          empty.hidden = false;
          empty.textContent = work.active ? "还没有步骤，正在等它开工…" : "（没有步骤记录）";
        }
      } else {
        if (empty) {
          empty.hidden = true;
        }
        work.steps.forEach(function (step, index) {
          var stepKey = String(step.id != null ? step.id : index);
          var storeKey = work.taskId + "|" + stepKey;
          var stepExpanded = state.groupStepExpanded[storeKey];
          if (typeof stepExpanded !== "boolean") {
            // 正在跑时自动展开步骤详情，随轮询更新
            stepExpanded = !!work.active;
          }
          var li = buildStepItem(step, index, stepKey, stepExpanded);
          li.dataset.workTaskId = work.taskId;
          li.dataset.workStepKey = storeKey;
          if (list) {
            list.appendChild(li);
          }
        });
      }
    }
    container.appendChild(frag);
  }

  function renderGroupRunningBubbles(session, shownTaskIds) {
    activeGroupWorkForSession(session.id).forEach(function (work) {
      if (shownTaskIds && shownTaskIds[work.taskId]) {
        return;
      }
      var name = groupWorkDisplayName(work);
      var item = makeEl("div", "msg agent group-running");
      item.dataset.taskId = work.taskId;
      var color = agentColorFor(work.agentId || name);
      item.style.setProperty("--agent-accent", color.border);
      var runningColors = agentReplyColorsFor(work.agentId || "", name);
      applyAgentReplyColor(
        item,
        runningColors ? runningColors.color : "",
        runningColors ? runningColors.light : ""
      );
      var meta = makeEl("div", "msg-meta");
      meta.appendChild(makeAgentAvatar(work.agentId, name));
      meta.appendChild(makeEl("span", "who", name));
      meta.appendChild(makeEl("span", "msg-status is-running", "工作中"));
      var n = work.steps && work.steps.length ? work.steps.length : 1;
      meta.appendChild(makeEl("span", "group-running-status", "正在干活 · 第" + n + "步"));
      var body = makeEl("div", "msg-body");
      renderGroupWorkBlock(body, work);
      item.appendChild(meta);
      item.appendChild(body);
      messageFeed.appendChild(item);
    });
  }

  function groupMessageError(meta) {
    var err = meta && meta.error ? String(meta.error).trim() : "";
    if (!err) {
      return "";
    }
    return "出错了：" + err;
  }

  function reconcileGroupWork(messages, sid) {
    (messages || []).forEach(function (msg) {
      if (!msg || msg.role !== "assistant") {
        return;
      }
      var meta = msg.meta && typeof msg.meta === "object" ? msg.meta : {};
      var tid = meta.task_id || msg.task_id || "";
      if (!tid) {
        return;
      }
      var entry = ensureGroupWork(tid, null);
      if (sid) {
        entry.sessionId = sid;
      }
      var aid = meta.agent_id || msg.agent_id || entry.agentId;
      if (aid) {
        entry.agentId = aid;
      }
      var aname = msg.agent_name || meta.agent_name || "";
      if (aname) {
        entry.agentName = aname;
      }
      if (meta.pending === false || (meta.status && !isTaskActive(meta.status))) {
        entry.active = false;
      }
    });
  }

  function formatNum(n) {
    var num = Number(n);
    if (!isFinite(num)) {
      return "0";
    }
    try {
      return num.toLocaleString("en-US");
    } catch (e) {
      return String(num);
    }
  }

  function formatShortDuration(ms) {
    var n = Number(ms) || 0;
    if (n <= 0) {
      return "";
    }
    if (n < 1000) {
      return Math.round(n) + " 毫秒";
    }
    return (n / 1000).toFixed(1) + " 秒";
  }

  function chatMessageStatus(msgMeta, work) {
    var st = (work && work.status) || (msgMeta && msgMeta.status) || "";
    var pending = !!(msgMeta && msgMeta.pending === true);
    if (pending || (work && work.active) || isTaskActive(st) || st === "pending") {
      return { text: "工作中", cls: "is-running" };
    }
    if (st === "failed" || st === "timeout" || (msgMeta && msgMeta.error)) {
      return { text: "失败", cls: "is-failed" };
    }
    if (st === "cancelled" || st === "interrupted") {
      return { text: "已停止", cls: "is-failed" };
    }
    return { text: "完成", cls: "is-done" };
  }

  function buildMessageUsage(msg, work) {
    var task = work && work.task ? work.task : null;
    var ti = task ? (Number(task.tokens_in) || 0) : (Number(msg.tokens_in) || 0);
    var to = task ? (Number(task.tokens_out) || 0) : (Number(msg.tokens_out) || 0);
    var cache = task ? (Number(task.cached_tokens) || 0) : 0;
    var meta = task && task.meta && typeof task.meta === "object" ? task.meta : {};
    var hasTok = !!meta.usage_recorded || ti > 0 || to > 0 || cache > 0;
    var dur = task ? taskElapsedFor(task) : 0;
    if (!dur && !hasTok) {
      return "";
    }
    var parts = [];
    if (dur > 0) {
      parts.push("用时 " + formatShortDuration(dur));
    }
    if (hasTok) {
      parts.push(
        "Token 输入 " + formatNum(ti) + "/输出 " + formatNum(to) + "/缓存 " + formatNum(cache)
      );
    }
    return parts.join(" · ");
  }

  function renderChatDiff(body, work) {
    if (!work) {
      return;
    }
    var diff = work.diff && typeof work.diff === "object" ? work.diff : {};
    var files = Array.isArray(diff.files) ? diff.files : [];
    if (!files.length) {
      return;
    }
    var totalAdded = 0;
    var totalRemoved = 0;
    files.forEach(function (file) {
      totalAdded += Number(file && file.added) || 0;
      totalRemoved += Number(file && file.deleted) || 0;
    });
    var card = makeEl("div", "chat-diff");
    if (work.diffOpen === false) {
      card.classList.add("is-collapsed");
    }
    var toggle = makeEl("button", "chat-diff-toggle");
    toggle.type = "button";
    toggle.dataset.diffTask = work.taskId || "";
    toggle.appendChild(makeEl("span", "chat-diff-caret", "▸"));
    var sum = makeEl("span", "chat-diff-summary");
    sum.appendChild(document.createTextNode("代码改动 · " + files.length + " 个文件 "));
    sum.appendChild(makeEl("span", "add", "+" + totalAdded));
    sum.appendChild(document.createTextNode(" "));
    sum.appendChild(makeEl("span", "del", "-" + totalRemoved));
    sum.appendChild(document.createTextNode(" 行"));
    toggle.appendChild(sum);
    card.appendChild(toggle);
    if (diff.note) {
      card.appendChild(makeEl("div", "chat-diff-note", String(diff.note)));
    }

    var diffBody = makeEl("div", "chat-diff-body");
    files.forEach(function (file) {
      var path = file && file.path ? String(file.path) : "（未知文件）";
      var fileOpen = !(work.diffFilesOpen && work.diffFilesOpen[path] === false);
      var fileCard = makeEl("div", "chat-diff-file");
      if (fileOpen) {
        fileCard.classList.add("is-open");
      }
      var head = makeEl("button", "chat-diff-file-head");
      head.type = "button";
      head.dataset.diffTask = work.taskId || "";
      head.dataset.diffFile = path;
      head.appendChild(makeEl("span", "chat-diff-arrow", fileOpen ? "▾" : "▸"));
      head.appendChild(makeEl("span", "chat-diff-path", path));
      head.appendChild(makeEl("span", "chat-diff-stat add", "+" + (Number(file.added) || 0)));
      head.appendChild(makeEl("span", "chat-diff-stat del", "-" + (Number(file.deleted) || 0)));
      fileCard.appendChild(head);

      var fileBody = makeEl("div", "chat-diff-file-body");
      var rows = parseDiffLines(file.diff || "");
      if (!rows.length) {
        fileBody.appendChild(makeEl(
          "div",
          "chat-diff-empty",
          file.diff ? String(file.diff) : "（没有可显示的行）"
        ));
      }
      rows.forEach(function (row) {
        if (row.type === "hunk") {
          fileBody.appendChild(makeEl("div", "diff-line diff-hunk", row.text));
          return;
        }
        if (row.type === "meta") {
          fileBody.appendChild(makeEl("div", "diff-line diff-meta", row.text));
          return;
        }
        var lineEl = makeEl("div", "diff-line diff-" + row.type);
        lineEl.appendChild(makeEl("span", "diff-mark", row.mark));
        lineEl.appendChild(makeEl("span", "diff-text", row.text));
        fileBody.appendChild(lineEl);
      });
      fileCard.appendChild(fileBody);
      diffBody.appendChild(fileCard);
    });
    card.appendChild(diffBody);
    body.appendChild(card);
  }

  // ---------- T48 MCP 工具调用可折叠卡片 ----------

  function mcpDurationText(ms) {
    var value = Number(ms) || 0;
    if (value < 1000) {
      return value + " 毫秒";
    }
    return (value / 1000).toFixed(value >= 10000 ? 0 : 1) + " 秒";
  }

  function clipText(text, limit) {
    var value = String(text == null ? "" : text).replace(/\s+/g, " ").trim();
    if (value.length > limit) {
      return value.slice(0, limit) + "…";
    }
    return value;
  }

  function mcpToolRecordSummary(record) {
    var server = record && record.server ? String(record.server) : "";
    var tool = record && record.tool ? String(record.tool) : (record && record.name ? String(record.name) : "工具");
    var argsText = record && record.arguments_json
      ? String(record.arguments_json)
      : (record && record.arguments ? JSON.stringify(record.arguments) : "{}");
    var resultText = record && record.error
      ? ("出错：" + record.error)
      : (record && record.result_summary ? record.result_summary : (record && record.result ? record.result : ""));
    return "🔧 " + server + "/" + tool +
      " · 参数 " + clipText(argsText, 60) +
      " · 用时 " + mcpDurationText(record && record.duration_ms) +
      " · 结果 " + clipText(resultText, 80);
  }

  function buildMcpToolCard(record) {
    if (!record || typeof record !== "object") {
      return null;
    }
    var details = makeEl("details", "mcp-tool-card" + (record.error ? " is-error" : ""));
    var summary = makeEl("summary", "mcp-tool-summary", mcpToolRecordSummary(record));
    details.appendChild(summary);
    var detail = makeEl("div", "mcp-tool-detail");
    var argsText = record.arguments_json
      ? String(record.arguments_json)
      : JSON.stringify(record.arguments || {}, null, 2);
    detail.appendChild(makeEl("div", "mcp-tool-label", "参数"));
    detail.appendChild(makeEl("pre", "mcp-tool-pre", argsText));
    detail.appendChild(makeEl("div", "mcp-tool-label", "结果"));
    var resultText = record.error
      ? ("调用失败：" + String(record.error))
      : String(record.result || "（空结果）");
    detail.appendChild(makeEl("pre", "mcp-tool-pre", resultText));
    details.appendChild(detail);
    return details;
  }

  function renderMcpToolCards(container, calls) {
    if (!container || !Array.isArray(calls) || !calls.length) {
      return;
    }
    var wrap = makeEl("div", "mcp-tool-cards");
    calls.forEach(function (record) {
      var card = buildMcpToolCard(record);
      if (card) {
        wrap.appendChild(card);
      }
    });
    if (wrap.childNodes.length) {
      container.appendChild(wrap);
    }
  }

  function restoreFeedScroll(nearBottom, prevTop) {
    if (!feedScroll) {
      return;
    }
    if (state.autoScroll !== false && nearBottom) {
      feedScroll.scrollTop = feedScroll.scrollHeight;
    } else {
      feedScroll.scrollTop = prevTop;
    }
  }

  function renderChat() {
    var session = activeSession();
    renderChatAgentChip();
    renderGroupMemberBar();
    renderSessionStats();
    var nearBottom = feedScroll
      ? (feedScroll.scrollHeight - feedScroll.scrollTop - feedScroll.clientHeight < 80)
      : true;
    var prevTop = feedScroll ? feedScroll.scrollTop : 0;
    messageFeed.textContent = "";
    var isGroup = !!(session && session.kind === "group");
    messageInput.placeholder = isGroup
      ? "群聊里写 @名字 说话（不 @ 就是全员都要回）"
      : "输入消息…";
    if (!isGroup) {
      closeMentionPopover();
    }

    if (!session) {
      chatTitle.textContent = "未选择会话";
      chatSub.textContent = "在左侧选择或新建一个会话";
      messageFeed.appendChild(makeEl(
        "div",
        "empty-state",
        "还没有会话，先在左侧点击「新建」，或直接在输入框发送消息。"
      ));
      restoreFeedScroll(false, 0);
      return;
    }

    chatTitle.textContent = session.title || "新会话";
    var memberCount = Array.isArray(session.members) ? session.members.length : 0;
    chatSub.textContent = isGroup
      ? ("群聊 · " + memberCount + " 位成员 · 共 " + state.messages.length + " 条消息")
      : ("共 " + state.messages.length + " 条消息 · 本地保存");

    var activeWorks = isGroup ? activeGroupWorkForSession(session.id) : [];
    if (state.messages.length === 0 && activeWorks.length === 0) {
      messageFeed.appendChild(makeEl(
        "div",
        "empty-state",
        isGroup ? "还没有消息，写一句，或 @某个成员 单独派活吧。" : "还没有消息，在下方输入框发一条吧。"
      ));
      restoreFeedScroll(nearBottom, prevTop);
      return;
    }

    var singleAgentId = isGroup ? "" : agentForSession(session.id);
    var singleAgent = singleAgentId ? findAgent(singleAgentId) : null;
    messageFeed.appendChild(makeEl("div", "date-divider", "消息记录"));
    var shownTaskIds = {};
    var tasksToLoad = {};
    state.messages.forEach(function (msg) {
      var roleClass = msg.role === "user" ? "owner" : "agent";
      var isCoord = !!(msg.meta && msg.meta.coordinator);
      var msgMeta = msg.meta && typeof msg.meta === "object" ? msg.meta : {};
      var fromMobile = !!(msg.meta && (msg.meta.from === "mobile" || msg.meta.source === "mobile"));
      var item = makeEl("div", "msg " + roleClass);
      var agentName = msg.agent_name || msgMeta.agent_name || "";
      var agentId = msgMeta.agent_id || msg.agent_id || "";
      if (roleClass === "agent") {
        if (isGroup) {
          if (!agentId && agentName) {
            agentId = findAgentIdByName(agentName);
          }
        } else {
          if (!agentId && singleAgentId) {
            agentId = singleAgentId;
          }
          if (!agentName && singleAgent) {
            agentName = singleAgent.name || "";
          }
        }
        if (!agentName) {
          agentName = "助手";
        }
      }
      if (isGroup && roleClass === "agent") {
        var accent = agentColorFor(agentId || agentName);
        item.classList.add("group-msg");
        item.style.setProperty("--agent-accent", accent.border);
        item.dataset.agentId = agentId;
      }

      var tid = msgMeta.task_id || msg.task_id || "";
      var work = null;
      if (roleClass === "agent" && tid && !isCoord) {
        work = ensureGroupWork(tid, null);
        if (!work.sessionId) {
          work.sessionId = session.id;
        }
        if (!work.agentId && agentId) {
          work.agentId = agentId;
        }
        if (!work.agentName && agentName) {
          work.agentName = agentName;
        }
        var stFromMsg = msgMeta.status || "";
        if (msgMeta.pending === true || isTaskActive(stFromMsg)) {
          work.active = true;
          if (!work.touched) {
            work.expanded = true;
          }
        } else if (msgMeta.pending === false || (stFromMsg && !isTaskActive(stFromMsg))) {
          work.active = false;
        }
        if (!work.loaded && !work.loading) {
          tasksToLoad[tid] = true;
        }
        if (!isGroup) {
          if (!agentId && work.agentId) {
            agentId = work.agentId;
          }
          if ((!agentName || agentName === "助手") && work.agentName) {
            agentName = work.agentName;
          }
        }
      }

      // T45：按这条消息所属智能体给正文和名字行着色（群聊里各智能体互不影响）
      if (roleClass === "agent" && !isCoord) {
        var replyColors = agentReplyColorsFor(agentId, agentName);
        applyAgentReplyColor(
          item,
          replyColors ? replyColors.color : "",
          replyColors ? replyColors.light : ""
        );
      }

      var meta = makeEl("div", "msg-meta");
      if (roleClass === "agent" && !isCoord) {
        meta.appendChild(makeAgentAvatar(agentId || agentName, agentName || "助手"));
        meta.appendChild(makeEl("span", "who", agentName || "助手"));
        var stInfo = chatMessageStatus(msgMeta, work);
        meta.appendChild(makeEl("span", "msg-status " + stInfo.cls, stInfo.text));
        meta.appendChild(makeEl("span", "time", formatTime(msg.created_at)));
      } else {
        var whoText = roleClass === "owner" ? "我" : (isCoord ? "协调者" : "助手");
        if (fromMobile && roleClass === "owner") {
          whoText = "我（手机" + (msg.meta.device_name ? " · " + msg.meta.device_name : "") + "）";
        }
        meta.appendChild(makeEl("span", "who", whoText));
        meta.appendChild(makeEl("span", "time", formatTime(msg.created_at)));
      }

      var body = makeEl("div", "msg-body");
      if (isCoord) {
        renderCoordinatorBody(body, msg.meta);
      } else if (msg.content) {
        body.appendChild(makeEl("div", "msg-text", msg.content));
      }
      // T48：直连模型的 MCP 工具调用记录，渲染成可折叠小卡片
      if (!isCoord && msgMeta && Array.isArray(msgMeta.mcp_tool_calls) && msgMeta.mcp_tool_calls.length) {
        renderMcpToolCards(body, msgMeta.mcp_tool_calls);
      }
      if (isGroup && roleClass === "agent") {
        var errText = groupMessageError(msgMeta);
        if (errText) {
          body.appendChild(makeEl("div", "msg-error", errText));
        }
      }
      if (roleClass === "agent" && tid && !isCoord) {
        shownTaskIds[tid] = true;
        if (work) {
          var showWork = work.active || (
            work.loaded && (
              (work.steps && work.steps.length) ||
              (work.task && isTaskActive(work.status))
            )
          );
          if (showWork) {
            renderGroupWorkBlock(body, work);
          }
          renderChatDiff(body, work);
        }
      }
      if (Array.isArray(msg.attachments) && msg.attachments.length) {
        var attWrap = makeEl("div", "msg-attachments");
        msg.attachments.forEach(function (att) {
          var name = att && att.name ? String(att.name) : "附件";
          var chip = makeEl("span", "msg-attach", name);
          if (att && att.size) {
            chip.title = formatSize(att.size);
          }
          attWrap.appendChild(chip);
        });
        body.appendChild(attWrap);
      }

      item.appendChild(meta);
      item.appendChild(body);
      // T47：每条智能体回复下面加「🔊 念 / ⏹ 停」按钮
      if (roleClass === "agent" && !isCoord && typeof msg.content === "string" &&
          msg.content.trim() && msgMeta.pending !== true) {
        var speakMsgId = speechMessageId(msg);
        var isSpeaking = !!state.speak.playingId && state.speak.playingId === speakMsgId;
        var speakBtn = makeEl(
          "button",
          "msg-speak-btn" + (isSpeaking ? " is-playing" : ""),
          isSpeaking ? "⏹ 停" : "🔊 念"
        );
        speakBtn.type = "button";
        speakBtn.dataset.action = "speak";
        speakBtn.dataset.msgId = speakMsgId;
        speakBtn.setAttribute("aria-pressed", isSpeaking ? "true" : "false");
        speakBtn.title = isSpeaking ? "停止播报这条回复" : "把这条回复念出来";
        var msgActions = makeEl("div", "msg-actions");
        msgActions.appendChild(speakBtn);
        item.appendChild(msgActions);
      }
      if (roleClass === "agent" && !isCoord) {
        var usageText = buildMessageUsage(msg, work);
        if (usageText) {
          item.appendChild(makeEl("div", "msg-usage", usageText));
        }
      }
      messageFeed.appendChild(item);
    });

    if (isGroup) {
      renderGroupRunningBubbles(session, shownTaskIds);
    }
    Object.keys(tasksToLoad).forEach(function (tid) {
      refreshGroupWork(tid);
    });

    restoreFeedScroll(nearBottom, prevTop);
  }

  // ---------- T35 会话详细信息条 ----------

  function statsTokenText(tok) {
    if (!tok || typeof tok !== "object" || tok.total === null || tok.total === undefined) {
      return "暂无";
    }
    return "输入 " + formatNum(tok.input) + " / 输出 " + formatNum(tok.output) +
      " / 缓存 " + formatNum(tok.cache) + " / 合计 " + formatNum(tok.total);
  }

  function statsCodeText(code) {
    if (!code || typeof code !== "object" ||
        code.added === null || code.added === undefined) {
      return "暂无";
    }
    return "新增 " + formatNum(code.added) + " 行 / 删除 " + formatNum(code.removed) +
      " 行 / 涉及文件 " + formatNum(code.files) + " 个";
  }

  function renderSessionStats() {
    if (!sessionStats || !statsSummary || !statsDetail) {
      return;
    }
    var session = activeSession();
    if (!session) {
      sessionStats.hidden = true;
      return;
    }
    sessionStats.hidden = false;
    if (statsDetail) {
      statsDetail.hidden = !state.stats.open;
    }
    if (statsToggle) {
      statsToggle.textContent = state.stats.open ? "收起" : "详情";
      statsToggle.setAttribute("aria-expanded", state.stats.open ? "true" : "false");
    }
    var data = state.stats.sessionId === session.id ? state.stats.data : null;
    if (!data) {
      statsSummary.textContent = "对话 0 轮";
      if (statsConversation) {
        statsConversation.textContent = "暂无";
      }
      if (statsTokens) {
        statsTokens.textContent = "暂无";
      }
      if (statsSessions) {
        statsSessions.textContent = "暂无";
      }
      if (statsTools) {
        statsTools.textContent = "暂无";
      }
      if (statsCode) {
        statsCode.textContent = "暂无";
      }
      return;
    }

    var length = data.length && typeof data.length === "object" ? data.length : {};
    var rounds = Number(length.rounds) || 0;
    var msgCount = Number(length.messages) || 0;
    var chars = Number(length.chars) || 0;
    var tokens = data.tokens && typeof data.tokens === "object" ? data.tokens : {};
    var conversations = data.conversations && typeof data.conversations === "object"
      ? data.conversations : {};
    var tools = Array.isArray(data.tools) ? data.tools : [];
    var totalCalls = Number(data.total_calls) || 0;
    var code = data.code && typeof data.code === "object" ? data.code : {};

    var parts = [];
    parts.push("对话 " + rounds + " 轮");
    if (msgCount > 0 || chars > 0) {
      parts.push(formatNum(msgCount) + " 条");
      parts.push(formatNum(chars) + " 字");
    }
    if (tokens.total !== null && tokens.total !== undefined) {
      parts.push(
        "Token " + formatNum(tokens.input) + "/" + formatNum(tokens.output) + "/" +
        formatNum(tokens.cache)
      );
    }
    if (totalCalls > 0) {
      parts.push("工具 " + formatNum(totalCalls) + " 次");
    }
    if (code.added !== null && code.added !== undefined) {
      parts.push("代码 +" + formatNum(code.added) + " −" + formatNum(code.removed) + " 行");
    }
    statsSummary.textContent = parts.join(" · ");

    if (statsConversation) {
      statsConversation.textContent = rounds + " 轮 / " + formatNum(msgCount) +
        " 条 / " + formatNum(chars) + " 字";
    }
    if (statsTokens) {
      statsTokens.textContent = statsTokenText(tokens);
    }
    if (statsSessions) {
      var allSessions = conversations.all_sessions;
      var agentSessions = conversations.agent_sessions;
      statsSessions.textContent = "全部会话 " +
        (allSessions === null || allSessions === undefined ? "暂无" : formatNum(allSessions) + " 个") +
        "；本智能体 " +
        (agentSessions === null || agentSessions === undefined ? "暂无" : formatNum(agentSessions) + " 个");
    }
    if (statsTools) {
      statsTools.textContent = "";
      if (!tools.length || totalCalls <= 0) {
        statsTools.appendChild(makeEl("span", "stats-value", "暂无"));
      } else {
        tools.forEach(function (item) {
          var name = item && item.name ? String(item.name) : "步骤";
          var count = Number(item && item.count) || 0;
          var chip = makeEl("span", "stats-tool");
          chip.appendChild(document.createTextNode(name + " ×"));
          chip.appendChild(makeEl("b", "", String(count)));
          statsTools.appendChild(chip);
        });
      }
    }
    if (statsCode) {
      statsCode.textContent = statsCodeText(code);
    }
  }

  function loadSessionStats(sid) {
    if (!sid) {
      state.stats.sessionId = "";
      state.stats.data = null;
      renderSessionStats();
      return Promise.resolve();
    }
    if (state.activeId && sid !== state.activeId) {
      return Promise.resolve();
    }
    var seq = ++state.stats.seq;
    state.stats.loading = true;
    return api("/api/sessions/" + encodeURIComponent(sid) + "/stats").then(function (data) {
      if (seq !== state.stats.seq || state.activeId !== sid) {
        return;
      }
      state.stats.loading = false;
      state.stats.sessionId = sid;
      state.stats.data = data || null;
      renderSessionStats();
    }, function () {
      if (seq === state.stats.seq) {
        state.stats.loading = false;
      }
    });
  }

  function renderCoordinatorBody(body, meta) {
    var card = makeEl("div", "coord-card");
    var head = makeEl("div", "coord-head");
    head.appendChild(makeEl("span", "coord-label", "协调者"));
    head.appendChild(makeEl("span", "coord-status", meta.status || "进行中"));
    card.appendChild(head);

    var tasks = Array.isArray(meta.tasks) ? meta.tasks : [];
    if (tasks.length) {
      var list = makeEl("ul", "coord-tasks");
      tasks.forEach(function (task) {
        var row = makeEl("li", "coord-task");
        row.appendChild(makeEl("span", "coord-task-title", task.title || "子任务"));
        row.appendChild(makeEl("span", "coord-task-status", taskStatusText(task.status)));
        list.appendChild(row);
      });
      card.appendChild(list);
    } else if (meta.status !== "完成" && !meta.error) {
      card.appendChild(makeEl("div", "coord-waiting", "正在拆任务…"));
    }

    if (meta.error) {
      card.appendChild(makeEl("div", "coord-error", String(meta.error)));
    }
    if (meta.summary) {
      card.appendChild(makeEl("div", "coord-summary", meta.summary));
    }
    body.appendChild(card);
  }

  function pollCoordinator(msg) {
    var groupId = msg.meta && msg.meta.group_id;
    if (!groupId) {
      return;
    }
    api("/api/coordinator?id=" + encodeURIComponent(groupId)).then(function (data) {
      if (state.messages.indexOf(msg) === -1) {
        return;
      }
      msg.meta.status = data.status || "进行中";
      msg.meta.tasks = Array.isArray(data.tasks) ? data.tasks : [];
      msg.meta.summary = data.summary || "";
      msg.meta.error = "";
      if (state.activeId) {
        renderChat();
      }
      if (data.status === "完成") {
        loadTaskOverview();
        return;
      }
      window.setTimeout(function () {
        pollCoordinator(msg);
      }, 1000);
    }, function (err) {
      if (state.messages.indexOf(msg) === -1) {
        return;
      }
      if (err && err.status === 404) {
        msg.meta.error = err.message || "协调者任务不存在";
        renderChat();
        return;
      }
      window.setTimeout(function () {
        pollCoordinator(msg);
      }, 1000);
    });
  }

  function sendCoordinator(text) {
    setSending(true);
    var targetId = null;
    var coordMsg = null;
    ensureActiveSession().then(function (session) {
      targetId = session.id;
      var now = Date.now();
      state.messages.push({
        id: "local_user_" + now,
        role: "user",
        content: text,
        created_at: now,
        attachments: []
      });
      coordMsg = {
        id: "local_coord_" + now,
        role: "assistant",
        content: "",
        created_at: now,
        attachments: [],
        meta: {
          coordinator: true,
          group_id: "",
          status: "进行中",
          tasks: [],
          summary: "",
          error: ""
        }
      };
      state.messages.push(coordMsg);
      messageInput.value = "";
      autoResize();
      renderChat();
      return apiJson("/api/coordinator/run", "POST", { text: text });
    }).then(function (data) {
      setSending(false);
      coordMsg.meta.group_id = data.group_id || "";
      if (coordMsg.meta.group_id) {
        pollCoordinator(coordMsg);
      }
      if (state.activeId === targetId) {
        renderChat();
      }
      loadSessions().catch(function () {});
    }, function (err) {
      setSending(false);
      var text = err && err.message ? err.message : "协调者启动失败";
      if (coordMsg) {
        coordMsg.meta.error = text;
        if (state.activeId === targetId) {
          renderChat();
        }
      }
      toast(text);
    });
  }

  function renderPending() {
    pendingFiles.textContent = "";
    if (!state.pending.length) {
      pendingFiles.hidden = true;
      return;
    }
    pendingFiles.hidden = false;
    state.pending.forEach(function (att, index) {
      var chip = makeEl("span", "pending-chip");
      chip.appendChild(makeEl("span", "pending-name", att.name));
      chip.appendChild(makeEl("span", "pending-size", formatSize(att.size)));
      var removeBtn = makeEl("button", "pending-remove", "×");
      removeBtn.type = "button";
      removeBtn.dataset.index = String(index);
      removeBtn.title = "移除附件";
      chip.appendChild(removeBtn);
      pendingFiles.appendChild(chip);
    });
  }

  var TASK_STATUS_TEXT = {
    queued: "排队中",
    running: "跑着",
    needs_input: "等待输入",
    waiting_confirm: "等待确认",
    done: "完成",
    failed: "失败",
    cancelled: "已停止",
    interrupted: "已中断",
    timeout: "超时"
  };

  function taskStatusText(status) {
    return TASK_STATUS_TEXT[status] || status || "未知";
  }

  function isTaskActive(status) {
    return status === "queued" || status === "running" || status === "waiting_confirm";
  }

  function taskElapsedFor(task) {
    if (!task) {
      return 0;
    }
    if (isTaskActive(task.status)) {
      var start = task.started_at || task.created_at || Date.now();
      return Math.max(0, Date.now() - start);
    }
    if (typeof task.elapsed_ms === "number" && task.elapsed_ms > 0) {
      return task.elapsed_ms;
    }
    if (typeof task.duration_ms === "number" && task.duration_ms > 0) {
      return task.duration_ms;
    }
    if (task.started_at && task.finished_at) {
      return Math.max(0, task.finished_at - task.started_at);
    }
    return 0;
  }

  function taskElapsedMs() {
    return taskElapsedFor(state.task);
  }

  function taskDotClass(status) {
    if (status === "queued") {
      return "is-queued";
    }
    if (status === "running" || status === "needs_input" || status === "waiting_confirm") {
      return "is-running";
    }
    if (status === "done") {
      return "is-done";
    }
    if (status === "failed" || status === "timeout") {
      return "is-error";
    }
    if (status === "cancelled" || status === "interrupted") {
      return "is-stopped";
    }
    return "";
  }

  function formatElapsed(ms) {
    var sec = Math.floor((Number(ms) || 0) / 1000);
    if (sec < 60) {
      return sec + " 秒";
    }
    var min = Math.floor(sec / 60);
    var rest = sec % 60;
    if (min < 60) {
      return min + " 分 " + pad2(rest) + " 秒";
    }
    var hour = Math.floor(min / 60);
    return hour + " 小时 " + pad2(min % 60) + " 分";
  }

  // ---------- T10 改动审查 ----------

  function loadReview(tid) {
    if (!tid) {
      return Promise.resolve();
    }
    state.reviewLoadingId = tid;
    var seq = ++state.reviewSeq;
    return api("/api/review?id=" + encodeURIComponent(tid)).then(function (data) {
      if (seq !== state.reviewSeq) {
        return;
      }
      state.reviewLoadingId = null;
      state.reviewFailedId = null;
      state.review = data;
      state.reviewTaskId = tid;
      renderReview();
    }, function (err) {
      if (seq !== state.reviewSeq) {
        return;
      }
      state.reviewLoadingId = null;
      state.reviewFailedId = tid;
      renderReview();
      toast("加载改动失败：" + (err && err.message ? err.message : "网络错误"));
    });
  }

  function ensureReviewFor(task) {
    if (!task || !task.id) {
      return;
    }
    if (state.reviewTaskId === task.id) {
      if (state.review || state.reviewLoadingId === task.id || state.reviewFailedId === task.id) {
        return;
      }
    }
    state.reviewTaskId = task.id;
    state.review = null;
    state.reviewFailedId = null;
    state.reviewPendingNote = null;
    state.reviewDraftOpen = false;
    loadReview(task.id);
  }

  function parseDiffLines(diffText) {
    var rows = [];
    var lines = String(diffText || "").split("\n");
    var oldLine = 0;
    var newLine = 0;
    var inHunk = false;
    for (var i = 0; i < lines.length; i += 1) {
      var line = lines[i].replace(/\r$/, "");
      if (!inHunk) {
        if (line.indexOf("diff --git ") === 0 || line.indexOf("index ") === 0 ||
            line.indexOf("--- ") === 0 || line.indexOf("+++ ") === 0) {
          continue;
        }
        if (line.indexOf("@@") === 0) {
          var m = /^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/.exec(line);
          if (m) {
            oldLine = parseInt(m[1], 10);
            newLine = parseInt(m[2], 10);
          }
          inHunk = true;
          rows.push({ type: "hunk", text: line });
          continue;
        }
        if (line && (line.indexOf("Binary files") === 0 || line.charAt(0) === "（")) {
          rows.push({ type: "meta", text: line });
        }
        continue;
      }
      if (line.indexOf("\\ No newline") === 0) {
        continue;
      }
      if (line.charAt(0) === "+") {
        rows.push({ type: "add", line: newLine, side: "new", mark: "+", text: line.slice(1) });
        newLine += 1;
      } else if (line.charAt(0) === "-") {
        rows.push({ type: "del", line: oldLine, side: "old", mark: "-", text: line.slice(1) });
        oldLine += 1;
      } else if (line.charAt(0) === " ") {
        rows.push({ type: "ctx", line: newLine, side: "new", mark: " ", text: line.slice(1) });
        oldLine += 1;
        newLine += 1;
      } else if (line !== "") {
        rows.push({ type: "ctx", line: newLine, side: "new", mark: " ", text: line });
      }
    }
    return rows;
  }

  function notesForLine(notes, file, side, line) {
    var out = [];
    for (var i = 0; i < notes.length; i += 1) {
      var n = notes[i];
      if (n.file === file && n.side === side && Number(n.line) === Number(line)) {
        out.push(n);
      }
    }
    return out;
  }

  function makeNoteRow(note, prefix) {
    var row = makeEl("div", "review-note");
    row.dataset.noteId = note.id || "";
    var label = prefix || "";
    row.appendChild(makeEl("span", "review-note-text", label + (note.text || "")));
    var delBtn = makeEl("button", "note-delete", "删除");
    delBtn.type = "button";
    delBtn.dataset.noteId = note.id || "";
    row.appendChild(delBtn);
    return row;
  }

  function makeNoteForm(file, side, line) {
    var form = makeEl("div", "note-form-row");
    form.dataset.file = file;
    form.dataset.side = side;
    form.dataset.line = String(line);
    var input = makeEl("input", "note-input");
    input.type = "text";
    input.placeholder = "输入批注（第 " + line + " 行）…";
    input.setAttribute("aria-label", "批注内容");
    var submit = makeEl("button", "note-submit", "提交");
    submit.type = "button";
    var cancel = makeEl("button", "note-cancel", "取消");
    cancel.type = "button";
    form.appendChild(input);
    form.appendChild(submit);
    form.appendChild(cancel);
    return form;
  }

  function renderReview() {
    var task = state.task;
    if (!task) {
      reviewBox.hidden = true;
      return;
    }
    reviewBox.hidden = false;
    var data = (state.review && state.reviewTaskId === task.id) ? state.review : null;
    var draft = data ? (data.commit_draft || "") : "";
    showDraftBtn.textContent = state.reviewDraftOpen ? "收起草稿" : "提交信息草稿";
    if (state.reviewDraftOpen) {
      reviewDraft.hidden = false;
      reviewDraftText.textContent = draft || "正在生成提交信息草稿…";
    } else {
      reviewDraft.hidden = true;
    }

    if (data && data.diff_note) {
      reviewDiffNote.hidden = false;
      reviewDiffNote.textContent = data.diff_note;
    } else {
      reviewDiffNote.hidden = true;
      reviewDiffNote.textContent = "";
    }

    reviewFiles.textContent = "";
    if (!data) {
      var tip = isTaskActive(task.status) ? "任务结束后在这里显示改动。" : "正在加载改动…";
      reviewFiles.appendChild(makeEl("div", "review-empty", tip));
    } else {
      var files = Array.isArray(data.files) ? data.files : [];
      var notes = Array.isArray(data.notes) ? data.notes : [];
      if (!files.length) {
        reviewFiles.appendChild(makeEl("div", "review-empty", data.diff_note || "没有检测到文件改动"));
      }
      files.forEach(function (file) {
        var path = file.path || "";
        var collapseKey = task.id + "|" + path;
        var collapsed = !!state.reviewCollapsed[collapseKey];
        var card = makeEl("div", "review-file");
        if (collapsed) {
          card.classList.add("is-collapsed");
        }
        var head = makeEl("button", "review-file-head");
        head.type = "button";
        head.dataset.file = path;
        head.dataset.key = collapseKey;
        head.appendChild(makeEl("span", "review-file-arrow", collapsed ? "▸" : "▾"));
        head.appendChild(makeEl("span", "review-file-path", path));
        if (file.is_new) {
          head.appendChild(makeEl("span", "review-file-badge", "新文件"));
        }
        head.appendChild(makeEl("span", "review-file-stat add", "+" + (Number(file.added) || 0)));
        head.appendChild(makeEl("span", "review-file-stat del", "-" + (Number(file.deleted) || 0)));
        card.appendChild(head);

        var body = makeEl("div", "review-file-body");
        var rows = parseDiffLines(file.diff || "");
        var matched = {};
        rows.forEach(function (row) {
          if (row.type === "hunk") {
            body.appendChild(makeEl("div", "diff-line diff-hunk", row.text));
            return;
          }
          if (row.type === "meta") {
            body.appendChild(makeEl("div", "diff-line diff-meta", row.text));
            return;
          }
          var lineEl = makeEl("div", "diff-line diff-" + row.type);
          var lineNotes = notesForLine(notes, path, row.side, row.line);
          if (lineNotes.length) {
            lineEl.classList.add("has-note");
          }
          var numBtn = makeEl("button", "diff-linenum", String(row.line));
          numBtn.type = "button";
          numBtn.dataset.file = path;
          numBtn.dataset.line = String(row.line);
          numBtn.dataset.side = row.side;
          numBtn.title = "点击添加批注";
          lineEl.appendChild(numBtn);
          lineEl.appendChild(makeEl("span", "diff-mark", row.mark));
          lineEl.appendChild(makeEl("span", "diff-text", row.text));
          body.appendChild(lineEl);
          lineNotes.forEach(function (note) {
            matched[note.id] = true;
            body.appendChild(makeNoteRow(note));
          });
          var pending = state.reviewPendingNote;
          if (pending && pending.file === path && pending.side === row.side &&
              Number(pending.line) === Number(row.line)) {
            body.appendChild(makeNoteForm(path, row.side, row.line));
          }
        });
        // 行号对不上的批注也挂在文件末尾，避免看不到
        notes.forEach(function (note) {
          if (note.file === path && !matched[note.id]) {
            body.appendChild(makeNoteRow(note, "第 " + note.line + " 行（" + (note.side_label || note.side) + "）："));
          }
        });
        card.appendChild(body);
        reviewFiles.appendChild(card);
      });
    }

    reviewFollowups.textContent = "";
    var followups = data && Array.isArray(data.followups) ? data.followups : [];
    if (followups.length) {
      reviewFollowups.hidden = false;
      reviewFollowups.appendChild(makeEl("div", "review-followup-title", "批注跟进任务"));
      followups.forEach(function (t) {
        var item = makeEl("div", "review-followup-item");
        item.appendChild(makeEl("span", "review-followup-name", t.title || "批注修改"));
        item.appendChild(makeEl("span", "review-followup-status", t.status_label || taskStatusText(t.status)));
        reviewFollowups.appendChild(item);
      });
    } else {
      reviewFollowups.hidden = true;
    }
  }

  function submitReviewNote(btn) {
    var form = btn.closest(".note-form-row");
    if (!form) {
      return;
    }
    var input = form.querySelector(".note-input");
    var text = input ? input.value.trim() : "";
    if (!text) {
      toast("批注内容不能为空");
      if (input) {
        input.focus();
      }
      return;
    }
    var task = state.task;
    if (!task) {
      return;
    }
    btn.disabled = true;
    apiJson("/api/review/note", "POST", {
      task_id: task.id,
      file: form.dataset.file,
      line: Number(form.dataset.line),
      side: form.dataset.side,
      text: text
    }).then(function (data) {
      if (state.review && state.reviewTaskId === task.id) {
        if (!Array.isArray(state.review.notes)) {
          state.review.notes = [];
        }
        if (data.note) {
          state.review.notes.push(data.note);
        }
      }
      state.reviewPendingNote = null;
      renderReview();
      toast("已添加批注");
    }, function (err) {
      btn.disabled = false;
      toast("添加批注失败：" + (err && err.message ? err.message : "网络错误"));
    });
  }

  function deleteReviewNote(noteId) {
    var task = state.task;
    if (!noteId || !task) {
      return;
    }
    api("/api/review/note?id=" + encodeURIComponent(noteId), { method: "DELETE" }).then(function () {
      if (state.review && state.reviewTaskId === task.id && Array.isArray(state.review.notes)) {
        state.review.notes = state.review.notes.filter(function (n) {
          return n.id !== noteId;
        });
      }
      renderReview();
      toast("已删除批注");
    }, function (err) {
      toast("删除批注失败：" + (err && err.message ? err.message : "网络错误"));
    });
  }

  function sendReviewNotes() {
    var task = state.task;
    if (!task) {
      return;
    }
    var notes = (state.review && state.reviewTaskId === task.id && Array.isArray(state.review.notes))
      ? state.review.notes : [];
    if (!notes.length) {
      toast("还没有批注，先点行号添加批注");
      return;
    }
    sendNotesBtn.disabled = true;
    apiJson("/api/review/send", "POST", {
      task_id: task.id,
      note_ids: notes.map(function (n) {
        return n.id;
      })
    }).then(function (data) {
      sendNotesBtn.disabled = false;
      toast(data.notice ? data.notice : "已把批注发回给它");
      loadReview(task.id);
      loadTaskOverview();
    }, function (err) {
      sendNotesBtn.disabled = false;
      toast("发送批注失败：" + (err && err.message ? err.message : "网络错误"));
    });
  }

  function fallbackCopyText(text, done) {
    var area = document.createElement("textarea");
    area.value = text;
    area.style.position = "fixed";
    area.style.opacity = "0";
    document.body.appendChild(area);
    area.select();
    try {
      document.execCommand("copy");
      done();
    } catch (e) {
      toast("复制失败，请手动选中复制");
    }
    document.body.removeChild(area);
  }

  function copyDraft() {
    var task = state.task;
    if (!task) {
      return;
    }
    var text = (state.review && state.reviewTaskId === task.id) ? (state.review.commit_draft || "") : "";
    if (!text) {
      if (state.reviewTaskId === task.id && !state.review) {
        toast("提交信息草稿还在生成中");
      } else {
        loadReview(task.id);
        toast("正在生成提交信息草稿，请稍后再点复制");
      }
      return;
    }
    var done = function () {
      toast("已复制提交信息草稿");
    };
    if (window.navigator && window.navigator.clipboard && window.navigator.clipboard.writeText) {
      window.navigator.clipboard.writeText(text).then(done, function () {
        fallbackCopyText(text, done);
      });
    } else {
      fallbackCopyText(text, done);
    }
  }

  function renderSteps() {
    stepList.textContent = "";
    if (!state.steps.length) {
      taskPlaceholder.hidden = false;
      if (state.task && isTaskActive(state.task.status)) {
        taskPlaceholder.textContent = "任务已开始，等待步骤…";
      } else {
        taskPlaceholder.textContent = "在聊天区发送消息后，这里会一步步显示执行步骤。";
      }
      return;
    }
    taskPlaceholder.hidden = true;

    state.steps.forEach(function (step, index) {
      var stepKey = String(step.id != null ? step.id : index);
      // 复用 buildStepItem，群聊工作过程用同一套步骤渲染
      stepList.appendChild(buildStepItem(step, index, stepKey, !!state.expandedSteps[stepKey]));
    });
  }

  function renderTask() {
    var task = state.task;
    if (!task) {
      taskCount.textContent = "0";
      taskStatus.textContent = "当前任务：暂无进行中的任务";
      taskDesc.textContent = "在聊天区发送消息后，这里会显示任务状态和步骤进度。";
      taskDot.className = "task-dot";
      taskMeta.hidden = true;
      taskActions.hidden = true;
      if (taskCompress) {
        taskCompress.hidden = true;
      }
      state.steps = [];
      renderSteps();
      renderReview();
      renderGitTask();
      return;
    }

    var label = task.status_label || taskStatusText(task.status);
    checkDangerFromTask(task);
    taskCount.textContent = label;
    taskStatus.textContent = "当前任务：" + label +
      (task.cli ? " · " + task.cli : "") +
      (task.mode_label ? " · " + task.mode_label : "");

    var desc = task.title || task.prompt || "";
    if (task.error) {
      desc = desc ? (desc + "｜" + task.error) : task.error;
    } else if (task.final_answer && !isTaskActive(task.status)) {
      desc = task.final_answer;
    }
    taskDesc.textContent = desc || "等待任务输出…";

    taskDot.className = "task-dot";
    if (isTaskActive(task.status)) {
      taskDot.classList.add("is-running");
    } else if (task.status === "done") {
      taskDot.classList.add("is-done");
    } else if (task.status === "failed" || task.status === "timeout") {
      taskDot.classList.add("is-error");
    } else if (task.status === "cancelled" || task.status === "interrupted") {
      taskDot.classList.add("is-stopped");
    }

    taskMeta.hidden = false;
    taskElapsed.textContent = "用时 " + formatElapsed(taskElapsedMs());
    taskTokens.textContent = "Token 输入 " + (task.tokens_in || 0) +
      " · 输出 " + (task.tokens_out || 0) +
      " · 缓存 " + (task.cached_tokens || 0);

    taskActions.hidden = false;
    stopTaskBtn.disabled = !isTaskActive(task.status);
    retryTaskBtn.disabled = isTaskActive(task.status);

    renderTaskCompress(task);
    ensureReviewFor(task);
    renderReview();
    renderGitTask();
    renderSteps();
  }

  // ---------- T15 省 token 引擎 ----------

  function compressStatsText(stats) {
    var s = stats || {};
    var count = Number(s.count || 0);
    if (!count) {
      return "还没有压缩记录";
    }
    var orig = Number(s.orig_chars || 0);
    var comp = Number(s.comp_chars || 0);
    var pct = Number(s.saved_percent || 0);
    var savedTok = Number(s.saved_tokens || 0);
    return "省 token：原始 " + orig + " 字 → 压缩后 " + comp + " 字，省 " + pct +
      "%（共 " + count + " 次，约省 " + savedTok + " token）";
  }

  function renderCompressSetting() {
    if (!compressEnabled || !compressStateEl) {
      return;
    }
    var enabled = !!(state.compress && state.compress.enabled);
    compressEnabled.checked = enabled;
    compressStateEl.textContent = enabled ? "已开启" : "已关闭";
    compressStateEl.classList.toggle("is-on", enabled);
    if (compressStats) {
      compressStats.textContent = compressStatsText(state.compress && state.compress.stats);
    }
  }

  function loadCompressSetting() {
    return api("/api/compress/setting").then(function (data) {
      state.compress.enabled = !!(data && (data.enabled !== undefined ? data.enabled : data.effective_enabled));
      renderCompressSetting();
    }, function (err) {
      toast("读取省 token 设置失败：" + (err && err.message ? err.message : "网络错误"));
    });
  }

  function loadCompressStats() {
    return api("/api/compress/stats").then(function (data) {
      state.compress.stats = data;
      renderCompressSetting();
    }, function () {});
  }

  function saveCompressSetting(enabled) {
    if (state.compress.busy) {
      return;
    }
    state.compress.busy = true;
    apiJson("/api/compress/setting", "POST", { enabled: !!enabled }).then(function (data) {
      state.compress.busy = false;
      state.compress.enabled = !!(data && data.enabled);
      renderCompressSetting();
      toast(state.compress.enabled ? "已开启省 token 压缩" : "已关闭省 token 压缩");
      return loadCompressStats();
    }, function (err) {
      state.compress.busy = false;
      renderCompressSetting();
      toast("保存失败：" + (err && err.message ? err.message : "网络错误"));
    });
  }

  // ---------- T29 设置页「智能体与模型」 ----------

  function renderAgentCliList() {
    if (!agentCliList) {
      return;
    }
    agentCliList.textContent = "";
    var cli = state.agent.cli || {};
    var items = Array.isArray(cli.items) ? cli.items : [];
    if (!items.length) {
      agentCliList.appendChild(makeEl("div", "agent-empty", "还没有可检测的命令行 AI"));
      return;
    }
    items.forEach(function (item) {
      var row = makeEl("div", "agent-row" + (item.found ? "" : " is-missing"));
      var head = makeEl("div", "agent-row-head");
      head.appendChild(makeEl("span", "agent-name", item.name || item.id || ""));
      var isCurrent = !!item.id && item.id === cli.current;
      if (isCurrent) {
        head.appendChild(makeEl("span", "agent-badge is-default", "当前默认"));
      }
      head.appendChild(makeEl("span", "agent-status" + (item.found ? " is-ok" : ""),
        item.status_text || (item.found ? "已找到" : "没找到")));
      row.appendChild(head);
      if (item.found && item.path) {
        row.appendChild(makeEl("div", "agent-path", item.path));
      }
      if (!item.found && item.install_hint) {
        row.appendChild(makeEl("div", "agent-install-hint", "安装提示：" + item.install_hint));
      }
      var acts = makeEl("div", "agent-row-acts");
      var btn = makeEl("button", "task-btn", isCurrent ? "已是默认" : "设为默认");
      btn.type = "button";
      btn.disabled = isCurrent || !item.found;
      btn.addEventListener("click", function () {
        btn.disabled = true;
        apiJson("/api/agent/cli", "POST", { id: item.id }).then(function (data) {
          if (data && data.cli && data.providers) {
            renderAgentSettings(data);
          } else {
            return loadAgentSettings();
          }
          toast((data && data.message) || "默认命令行 AI 已切换");
        }, function (err) {
          btn.disabled = false;
          toast("切换默认命令行 AI 失败：" + (err && err.message ? err.message : "网络错误"));
        });
      });
      acts.appendChild(btn);
      row.appendChild(acts);
      agentCliList.appendChild(row);
    });
  }

  function renderAgentProviderList() {
    if (!agentProviderList) {
      return;
    }
    agentProviderList.textContent = "";
    var group = state.agent.providers || {};
    var items = Array.isArray(group.items) ? group.items : [];
    if (!items.length) {
      agentProviderList.appendChild(makeEl("div", "agent-empty", "还没有模型供应商配置"));
      return;
    }
    items.forEach(function (item) {
      var row = makeEl("div", "agent-row");
      var head = makeEl("div", "agent-row-head");
      head.appendChild(makeEl("span", "agent-name", item.name || item.id || ""));
      var isDefault = !!item.is_default || (!!item.id && item.id === group.current);
      if (isDefault) {
        head.appendChild(makeEl("span", "agent-badge is-default", "当前默认"));
      }
      var keySpan = makeEl("span", "agent-key" + (item.has_key ? "" : " is-empty"),
        item.has_key ? (item.key_masked || "已设置") : "未设置");
      head.appendChild(keySpan);
      row.appendChild(head);
      var metaParts = [];
      if (item.model) {
        metaParts.push("模型 " + item.model);
      }
      if (item.base_url) {
        metaParts.push(item.base_url);
      }
      if (metaParts.length) {
        row.appendChild(makeEl("div", "agent-path", metaParts.join(" · ")));
      }

      var inputRow = makeEl("div", "agent-input-row");
      var input = makeEl("input");
      input.type = "password";
      input.placeholder = "输入新的 API Key";
      input.autocomplete = "new-password";
      input.setAttribute("aria-label", (item.name || item.id || "供应商") + " 的 API Key");
      inputRow.appendChild(input);

      var saveBtn = makeEl("button", "task-btn primary", "保存");
      saveBtn.type = "button";
      var testBtn = makeEl("button", "task-btn", "测试");
      testBtn.type = "button";
      var defBtn = makeEl("button", "task-btn", isDefault ? "已是默认" : "设为默认");
      defBtn.type = "button";
      defBtn.disabled = isDefault;
      inputRow.appendChild(saveBtn);
      inputRow.appendChild(testBtn);
      inputRow.appendChild(defBtn);
      row.appendChild(inputRow);

      var result = makeEl("div", "agent-result");
      row.appendChild(result);

      saveBtn.addEventListener("click", function () {
        var value = input.value.trim();
        if (!value) {
          result.textContent = "请先输入 API Key";
          result.className = "agent-result is-fail";
          return;
        }
        saveBtn.disabled = true;
        result.textContent = "正在保存…";
        result.className = "agent-result";
        apiJson("/api/agent/provider-key", "POST", { id: item.id, api_key: value }).then(function (data) {
          saveBtn.disabled = false;
          var masked = (data && data.key_masked) ? data.key_masked : "（已保存）";
          item.has_key = true;
          item.key_masked = masked;
          keySpan.textContent = masked;
          keySpan.className = "agent-key";
          input.value = "";
          result.textContent = (data && data.message) ? data.message : ("已保存：" + masked);
          result.className = "agent-result is-ok";
          toast("已保存 " + (item.name || item.id) + " 的 Key：" + masked);
        }, function (err) {
          saveBtn.disabled = false;
          result.textContent = "保存失败：" + (err && err.message ? err.message : "网络错误");
          result.className = "agent-result is-fail";
        });
      });

      testBtn.addEventListener("click", function () {
        testBtn.disabled = true;
        result.textContent = "正在测试连通…";
        result.className = "agent-result";
        apiJson("/api/agent/provider-test", "POST", { id: item.id }).then(function (data) {
          testBtn.disabled = false;
          var ok = !!(data && data.ok);
          result.textContent = (data && data.message) ? data.message : (ok ? "连接成功" : "连接失败");
          result.className = "agent-result " + (ok ? "is-ok" : "is-fail");
        }, function (err) {
          testBtn.disabled = false;
          result.textContent = "测试失败：" + (err && err.message ? err.message : "网络错误");
          result.className = "agent-result is-fail";
        });
      });

      defBtn.addEventListener("click", function () {
        defBtn.disabled = true;
        result.textContent = "正在切换默认供应商…";
        result.className = "agent-result";
        apiJson("/api/agent/provider", "POST", { id: item.id }).then(function (data) {
          if (data && data.cli && data.providers) {
            renderAgentSettings(data);
          } else {
            return loadAgentSettings();
          }
          toast((data && data.message) || "默认模型供应商已切换");
        }, function (err) {
          defBtn.disabled = false;
          result.textContent = "设为默认失败：" + (err && err.message ? err.message : "网络错误");
          result.className = "agent-result is-fail";
        });
      });

      agentProviderList.appendChild(row);
    });
  }

  function renderAgentSettings(data) {
    var d = data || {};
    state.agent.cli = d.cli || { current: "", items: [] };
    state.agent.providers = d.providers || { current: "", items: [] };
    var items = state.agent.cli.items || [];
    var foundCount = 0;
    items.forEach(function (it) {
      if (it.found) {
        foundCount += 1;
      }
    });
    if (agentCliState) {
      agentCliState.textContent = items.length ? ("已找到 " + foundCount + " / " + items.length + " 个") : "未检测";
      agentCliState.classList.toggle("is-on", foundCount > 0);
    }
    renderAgentCliList();
    renderAgentProviderList();
  }

  function loadAgentSettings() {
    if (agentCliState) {
      agentCliState.textContent = "检测中…";
      agentCliState.classList.remove("is-on");
    }
    return api("/api/agent/settings").then(function (data) {
      renderAgentSettings(data);
      return data;
    }, function (err) {
      var msg = "读取智能体与模型设置失败：" + (err && err.message ? err.message : "网络错误");
      if (agentCliList) {
        agentCliList.textContent = "";
        agentCliList.appendChild(makeEl("div", "agent-empty", msg));
      }
      if (agentProviderList) {
        agentProviderList.textContent = "";
        agentProviderList.appendChild(makeEl("div", "agent-empty", msg));
      }
      if (agentCliState) {
        agentCliState.textContent = "读取失败";
        agentCliState.classList.remove("is-on");
      }
    });
  }

  if (agentCliRefreshBtn) {
    agentCliRefreshBtn.addEventListener("click", function () {
      loadAgentSettings();
    });
  }

  // ---------- T33 新建群聊弹窗 + @名字联想 ----------

  function groupMemberMentionName(mid) {
    var agent = findAgent(mid);
    if (agent && agent.name) {
      return agent.name;
    }
    var entry = null;
    Object.keys(state.groupWork).forEach(function (tid) {
      var work = state.groupWork[tid];
      if (!entry && work && work.agentId === mid && work.agentName) {
        entry = work;
      }
    });
    if (entry && entry.agentName) {
      return entry.agentName;
    }
    for (var i = state.messages.length - 1; i >= 0; i -= 1) {
      var msg = state.messages[i];
      var meta = msg && msg.meta && typeof msg.meta === "object" ? msg.meta : {};
      if (msg && msg.role === "assistant" && (meta.agent_id === mid || msg.agent_id === mid)) {
        var name = msg.agent_name || meta.agent_name || "";
        if (name) {
          return name;
        }
      }
    }
    return mid || "";
  }

  function groupMentionMembers() {
    var session = activeSession();
    if (!session || session.kind !== "group") {
      return [];
    }
    var members = Array.isArray(session.members) ? session.members : [];
    var out = [];
    members.forEach(function (mid) {
      var name = groupMemberMentionName(mid);
      if (mid && name) {
        out.push({ id: mid, name: name });
      }
    });
    return out;
  }

  function closeMentionPopover() {
    state.groupMention.open = false;
    state.groupMention.items = [];
    state.groupMention.activeIndex = 0;
    state.groupMention.query = "";
    if (mentionPopover) {
      mentionPopover.hidden = true;
    }
    if (mentionList) {
      mentionList.textContent = "";
    }
  }

  function renderMentionList() {
    if (!mentionList) {
      return;
    }
    mentionList.textContent = "";
    var items = state.groupMention.items || [];
    items.forEach(function (item, index) {
      var btn = makeEl("button", "mention-item");
      btn.type = "button";
      btn.setAttribute("role", "option");
      btn.dataset.index = String(index);
      btn.dataset.agentId = item.id;
      if (index === state.groupMention.activeIndex) {
        btn.classList.add("is-active");
        btn.setAttribute("aria-selected", "true");
      } else {
        btn.setAttribute("aria-selected", "false");
      }
      btn.appendChild(makeAgentAvatar(item.id, item.name, "agent-avatar-sm"));
      btn.appendChild(makeEl("span", "mention-name", item.name));
      mentionList.appendChild(btn);
    });
  }

  function updateMentionPopover() {
    var session = activeSession();
    if (!session || session.kind !== "group") {
      closeMentionPopover();
      return;
    }
    var input = messageInput;
    var caret = typeof input.selectionStart === "number" ? input.selectionStart : input.value.length;
    var before = input.value.slice(0, caret);
    var atPos = before.lastIndexOf("@");
    if (atPos < 0) {
      closeMentionPopover();
      return;
    }
    if (atPos > 0 && !/\s/.test(before.charAt(atPos - 1))) {
      closeMentionPopover();
      return;
    }
    var query = before.slice(atPos + 1);
    if (query.indexOf("\n") !== -1 || query.length > 40) {
      closeMentionPopover();
      return;
    }
    var q = query.toLowerCase();
    var items = groupMentionMembers().filter(function (item) {
      return !q || item.name.toLowerCase().indexOf(q) !== -1;
    });
    if (!items.length) {
      closeMentionPopover();
      return;
    }
    var changed = !state.groupMention.open || state.groupMention.query !== query;
    state.groupMention.open = true;
    state.groupMention.items = items;
    state.groupMention.query = query;
    state.groupMention.start = atPos;
    if (changed) {
      state.groupMention.activeIndex = 0;
    }
    if (state.groupMention.activeIndex >= items.length) {
      state.groupMention.activeIndex = 0;
    }
    renderMentionList();
    if (mentionPopover) {
      mentionPopover.hidden = false;
    }
  }

  function selectMention(index) {
    var items = state.groupMention.items || [];
    var item = items[index];
    if (!item) {
      return;
    }
    var input = messageInput;
    var caret = typeof input.selectionStart === "number" ? input.selectionStart : input.value.length;
    var start = state.groupMention.start;
    if (start < 0 || start > caret) {
      start = caret;
    }
    var insert = "@" + item.name + " ";
    input.value = input.value.slice(0, start) + insert + input.value.slice(caret);
    var pos = start + insert.length;
    if (input.setSelectionRange) {
      input.setSelectionRange(pos, pos);
    }
    closeMentionPopover();
    autoResize();
    input.focus();
  }

  function moveMentionActive(delta) {
    var items = state.groupMention.items || [];
    if (!items.length) {
      return;
    }
    var next = state.groupMention.activeIndex + delta;
    if (next < 0) {
      next = items.length - 1;
    }
    if (next >= items.length) {
      next = 0;
    }
    state.groupMention.activeIndex = next;
    renderMentionList();
  }

  function groupChoiceBoxes() {
    if (!groupMemberList) {
      return [];
    }
    return Array.prototype.slice.call(
      groupMemberList.querySelectorAll("input[type='checkbox']")
    );
  }

  function updateGroupPickCount() {
    if (!groupPickCount) {
      return;
    }
    var boxes = groupChoiceBoxes();
    var checked = 0;
    boxes.forEach(function (box) {
      if (box.checked) {
        checked += 1;
      }
    });
    groupPickCount.textContent = "已选 " + checked + " / " + boxes.length;
  }

  function renderGroupMemberChoices() {
    if (!groupMemberList) {
      return;
    }
    groupMemberList.textContent = "";
    var items = Array.isArray(state.agents.items) ? state.agents.items : [];
    if (!items.length) {
      groupMemberList.appendChild(makeEl(
        "div",
        "agent-empty",
        state.agents.loaded
          ? "还没有智能体，先点智能体区的「＋ 添加」添加一个。"
          : "正在读取智能体…"
      ));
      if (groupPickCount) {
        groupPickCount.textContent = "0";
      }
      return;
    }
    items.forEach(function (item) {
      var id = item && item.id ? String(item.id) : "";
      if (!id) {
        return;
      }
      var label = makeEl("label", "group-member-choice");
      var box = document.createElement("input");
      box.type = "checkbox";
      box.value = id;
      box.checked = true;
      box.addEventListener("change", updateGroupPickCount);
      label.appendChild(box);
      label.appendChild(makeAgentAvatar(id, item.name || id, "agent-avatar-sm"));
      var main = makeEl("span", "group-member-choice-main");
      main.appendChild(makeEl("span", "group-member-choice-name", item.name || id));
      var info = groupMemberStatus(item, null);
      main.appendChild(makeEl("span", "group-member-choice-status " + info.cls, info.text));
      label.appendChild(main);
      groupMemberList.appendChild(label);
    });
    updateGroupPickCount();
  }

  // 多人对话（大神模式）入口：有群聊就进最近那个，没有就开新建群聊弹窗
  function syncGroupModeEntry() {
    if (!groupModeEntry) {
      return;
    }
    var active = activeSession();
    var isGroup = !!(active && active.kind === "group");
    groupModeEntry.classList.toggle("is-active", isGroup);
  }

  function openGroupMode() {
    var list = Array.isArray(state.sessions) ? state.sessions : [];
    var latest = null;
    for (var i = 0; i < list.length; i += 1) {
      if (list[i] && list[i].kind === "group") {
        latest = list[i];
        break;
      }
    }
    if (latest && latest.id) {
      selectSession(latest.id);
    } else {
      openGroupCreateDialog();
    }
  }

  // T34：新建会话弹窗——列出已安装的智能体，单选一个再建会话
  function sessionAgentBoxes() {
    if (!sessionAgentList) {
      return [];
    }
    return Array.prototype.slice.call(sessionAgentList.querySelectorAll('input[type="radio"][name="sessionAgentPick"]'));
  }

  function renderSessionAgentChoices() {
    if (!sessionAgentList) {
      return;
    }
    sessionAgentList.textContent = "";
    var items = Array.isArray(state.agents.items) ? state.agents.items : [];
    if (!items.length) {
      sessionAgentList.appendChild(makeEl(
        "div",
        "agent-empty",
        state.agents.loaded ? "还没有智能体，先点「＋ 添加」装一个。" : "正在读取智能体…"
      ));
      return;
    }
    var defaultId = state.agents.defaultId || (items[0] && items[0].id) || "";
    items.forEach(function (item) {
      var id = item && item.id ? String(item.id) : "";
      if (!id) {
        return;
      }
      var label = makeEl("label", "group-member-choice session-agent-choice");
      var box = document.createElement("input");
      box.type = "radio";
      box.name = "sessionAgentPick";
      box.value = id;
      box.checked = id === defaultId;
      label.appendChild(box);
      label.appendChild(makeAgentAvatar(id, item.name || id, "agent-avatar-sm"));
      var main = makeEl("span", "group-member-choice-main");
      main.appendChild(makeEl("span", "group-member-choice-name", item.name || id));
      if (item.id === state.agents.defaultId) {
        main.appendChild(makeEl("span", "agent-default-badge", "默认"));
      }
      var info = groupMemberStatus(item, null);
      main.appendChild(makeEl("span", "group-member-choice-status " + info.cls, info.text));
      var sub = makeEl("span", "session-agent-choice-sub",
        (item.provider_name || "") + " · " + (item.model || "默认模型"));
      main.appendChild(sub);
      label.appendChild(main);
      sessionAgentList.appendChild(label);
    });
  }

  function openSessionAgentDialog() {
    if (!sessionAgentOverlay) {
      return;
    }
    if (sessionAgentError) {
      sessionAgentError.textContent = "";
    }
    renderSessionAgentChoices();
    sessionAgentOverlay.hidden = false;
    if (!state.agents.loaded) {
      loadAgents().then(function () {
        if (sessionAgentOverlay && !sessionAgentOverlay.hidden) {
          renderSessionAgentChoices();
        }
      });
    }
  }

  function closeSessionAgentDialog() {
    if (!sessionAgentOverlay) {
      return;
    }
    sessionAgentOverlay.hidden = true;
    if (sessionAgentError) {
      sessionAgentError.textContent = "";
    }
  }

  function confirmSessionAgentChoice() {
    var picked = "";
    sessionAgentBoxes().forEach(function (box) {
      if (box.checked && box.value) {
        picked = String(box.value);
      }
    });
    if (!picked) {
      if (sessionAgentError) {
        sessionAgentError.textContent = "先选一个智能体，再开始聊";
      }
      return;
    }
    closeSessionAgentDialog();
    createSessionRemote(picked).then(function () {
      toast("已新建会话");
      if (state.view !== "chat") {
        setView("chat");
      }
      if (messageInput) {
        messageInput.focus();
      }
    }).catch(function (err) {
      toast("新建会话失败：" + err.message);
    });
  }

  function openGroupCreateDialog() {
    if (!groupCreateOverlay) {
      return;
    }
    if (groupTitleInput) {
      groupTitleInput.value = "";
    }
    if (groupCreateError) {
      groupCreateError.textContent = "";
    }
    renderGroupMemberChoices();
    groupCreateOverlay.hidden = false;
    if (!state.agents.loaded) {
      loadAgents().then(function () {
        if (groupCreateOverlay && !groupCreateOverlay.hidden) {
          renderGroupMemberChoices();
        }
      });
    }
    if (groupTitleInput) {
      groupTitleInput.focus();
    }
  }

  function closeGroupCreateDialog() {
    if (!groupCreateOverlay) {
      return;
    }
    groupCreateOverlay.hidden = true;
    if (groupCreateError) {
      groupCreateError.textContent = "";
    }
  }

  function createGroupFromDialog() {
    if (!groupCreateOverlay || state.groupCreating) {
      return;
    }
    var ids = [];
    groupChoiceBoxes().forEach(function (box) {
      if (box.checked && box.value) {
        ids.push(String(box.value));
      }
    });
    if (!ids.length) {
      if (groupCreateError) {
        groupCreateError.textContent = "至少选择一个智能体才能建群聊";
      }
      return;
    }
    var title = groupTitleInput ? groupTitleInput.value.trim() : "";
    // T33：POST /api/sessions {kind:"group", members:[agent id], title?}
    var payload = { kind: "group", members: ids };
    if (title) {
      payload.title = title;
    }
    state.groupCreating = true;
    if (groupCreateConfirmBtn) {
      groupCreateConfirmBtn.disabled = true;
    }
    if (groupCreateError) {
      groupCreateError.textContent = "";
    }
    apiJson("/api/sessions", "POST", payload).then(function (data) {
      state.groupCreating = false;
      if (groupCreateConfirmBtn) {
        groupCreateConfirmBtn.disabled = false;
      }
      var session = data && data.session ? data.session : null;
      if (!session) {
        throw new Error("后端没有返回新建的群聊");
      }
      state.sessions.unshift(session);
      state.activeId = session.id;
      state.agentFilter = "";
      saveActiveId(session.id);
      state.messages = [];
      state.task = null;
      state.steps = [];
      state.expandedSteps = {};
      closeGroupCreateDialog();
      renderSessions();
      renderChat();
      renderTask();
      renderTaskOverview();
      renderAgents();
      loadSessionTasks(session.id);
      loadMessages(session.id).catch(function () {});
      if (state.view !== "chat") {
        setView("chat");
      }
      messageInput.focus();
      toast("已新建群聊：" + (session.title || ""));
    }, function (err) {
      state.groupCreating = false;
      if (groupCreateConfirmBtn) {
        groupCreateConfirmBtn.disabled = false;
      }
      if (groupCreateError) {
        groupCreateError.textContent = "建群失败：" + (err && err.message ? err.message : "网络错误");
      }
    });
  }

  // ---------- T31 主界面常驻「智能体」列表 + 添加/编辑弹窗 ----------

  function loadSessionAgents() {
    try {
      var raw = window.localStorage.getItem(SESSION_AGENTS_KEY);
      if (!raw) {
        return;
      }
      var parsed = JSON.parse(raw);
      if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
        state.sessionAgents = parsed;
      }
    } catch (e) {
      /* localStorage 不可用或内容损坏时忽略 */
    }
  }

  function saveSessionAgents() {
    try {
      window.localStorage.setItem(SESSION_AGENTS_KEY, JSON.stringify(state.sessionAgents || {}));
    } catch (e) {
      /* 隐私模式下 localStorage 不可用，忽略即可 */
    }
  }

  function findAgent(id) {
    if (!id) {
      return null;
    }
    var items = state.agents.items || [];
    for (var i = 0; i < items.length; i += 1) {
      if (items[i] && items[i].id === id) {
        return items[i];
      }
    }
    return null;
  }

  function agentForSession(sid) {
    if (!sid) {
      return "";
    }
    var mapped = state.sessionAgents ? state.sessionAgents[sid] : "";
    if (mapped && findAgent(mapped)) {
      return mapped;
    }
    var def = state.agents.defaultId;
    if (def && findAgent(def)) {
      return def;
    }
    var items = state.agents.items || [];
    return items.length ? (items[0].id || "") : "";
  }

  function renderChatAgentChip() {
    if (!chatAgentChip) {
      return;
    }
    var session = activeSession();
    if (session && session.kind === "group") {
      var count = Array.isArray(session.members) ? session.members.length : 0;
      chatAgentChip.hidden = false;
      chatAgentChip.textContent = "群聊 · " + count + " 人";
      chatAgentChip.title = "群聊里写 @名字 单独派活，不 @ 全员都要回";
      applyAgentReplyColor(chatAgentChip, "", "");
      return;
    }
    var aid = session ? agentForSession(session.id) : "";
    var agent = aid ? findAgent(aid) : null;
    if (!agent) {
      chatAgentChip.hidden = true;
      chatAgentChip.textContent = "";
      chatAgentChip.removeAttribute("title");
      applyAgentReplyColor(chatAgentChip, "", "");
      return;
    }
    chatAgentChip.hidden = false;
    chatAgentChip.textContent = "智能体：" + (agent.name || agent.id || "");
    var meta = [];
    if (agent.provider_name || agent.provider_id) {
      meta.push(agent.provider_name || agent.provider_id);
    }
    if (agent.model) {
      meta.push(agent.model);
    }
    chatAgentChip.title = meta.join(" · ");
    applyAgentReplyColor(chatAgentChip, agent.color || "", agent.color_light || agent.color || "");
  }

  function providerOptions() {
    var items = state.agent && state.agent.providers && Array.isArray(state.agent.providers.items)
      ? state.agent.providers.items : [];
    var out = [];
    items.forEach(function (item) {
      if (item && item.id) {
        out.push(item);
      }
    });
    return out.length ? out : FALLBACK_PROVIDER_PRESETS.slice();
  }

  function providerDefaultModel(providerId) {
    var items = providerOptions();
    for (var i = 0; i < items.length; i += 1) {
      if (items[i] && items[i].id === providerId) {
        return items[i].model || "";
      }
    }
    return "";
  }

  function populateProviderSelect(select, selectedId) {
    if (!select) {
      return "";
    }
    var items = providerOptions();
    select.textContent = "";
    var found = false;
    items.forEach(function (item) {
      var opt = makeEl("option", "", item.name || item.id);
      opt.value = item.id;
      opt.dataset.model = item.model || "";
      if (selectedId && item.id === selectedId) {
        opt.selected = true;
        found = true;
      }
      select.appendChild(opt);
    });
    if (selectedId && !found) {
      var extra = makeEl("option", "", selectedId);
      extra.value = selectedId;
      extra.dataset.model = "";
      select.appendChild(extra);
      found = true;
    }
    if (selectedId) {
      select.value = selectedId;
    } else if (select.options.length) {
      select.selectedIndex = 0;
    }
    return select.value;
  }

  function loadProviderPresets() {
    return api("/api/agent/settings").then(function (data) {
      if (data) {
        if (data.cli) {
          state.agent.cli = data.cli;
        }
        if (data.providers) {
          state.agent.providers = data.providers;
        }
      }
      return data;
    }, function () {
      return null;
    });
  }

  function agentRunningTitle(item) {
    var tid = item && item.running_task_id ? item.running_task_id : "";
    if (!tid) {
      return "";
    }
    var tasks = state.overviewTasks || [];
    for (var i = 0; i < tasks.length; i += 1) {
      if (tasks[i] && tasks[i].id === tid) {
        return String(tasks[i].title || tasks[i].prompt || "");
      }
    }
    return "";
  }

  function agentStatusDisplay(item) {
    var st = item && item.status ? item.status : "";
    var base = (item && item.status_text) || ({
      idle: "空闲",
      running: "正在干活",
      no_cli: "没装 CLI",
      no_key: "没配 Key"
    }[st] || st || "空闲");
    if (st === "running") {
      var title = agentRunningTitle(item).trim();
      if (title) {
        if (title.length > 20) {
          title = title.slice(0, 20) + "…";
        }
        return base + "：" + title;
      }
    }
    return base;
  }

  function buildAgentRow(id) {
    var li = makeEl("li", "agent-side-item");
    li.dataset.id = id;
    var main = makeEl("button", "agent-side-main");
    main.type = "button";
    var top = makeEl("div", "agent-side-top");
    var name = makeEl("span", "agent-side-name");
    top.appendChild(name);
    // T46：名字右边小字显示该智能体设置的快捷键（没设就隐藏）
    var hotkey = makeEl("span", "agent-side-hotkey");
    hotkey.hidden = true;
    top.appendChild(hotkey);
    var badge = makeEl("span", "agent-side-badge", "默认");
    badge.hidden = true;
    top.appendChild(badge);
    main.appendChild(top);
    var sub = makeEl("div", "agent-side-sub");
    main.appendChild(sub);
    var status = makeEl("div", "agent-side-status");
    var dot = makeEl("span", "agent-side-dot");
    dot.setAttribute("aria-hidden", "true");
    status.appendChild(dot);
    var statusText = makeEl("span", "agent-side-status-text");
    status.appendChild(statusText);
    main.appendChild(status);
    // T46b：点整行（主按钮区域）选中智能体并打开它的第一个对话；
    // 点「编辑」「默认」标记不触发，「＋ 会话」在行外本来就不会冒泡到这里
    li.addEventListener("click", function (event) {
      var target = event && event.target;
      if (target && target.closest && (
        target.closest(".agent-side-edit") || target.closest(".agent-side-badge")
      )) {
        return;
      }
      chooseAgent(id);
    });
    li.appendChild(main);
    var edit = makeEl("button", "agent-side-edit", "编辑");
    edit.type = "button";
    edit.addEventListener("click", function (event) {
      event.stopPropagation();
      openEditDialog(id);
    });
    li.appendChild(edit);
    li._name = name;
    li._hotkey = hotkey;
    li._badge = badge;
    li._sub = sub;
    li._status = status;
    li._dot = dot;
    li._statusText = statusText;
    li._main = main;
    li._edit = edit;
    return li;
  }

  function updateAgentRow(row, item, currentAgentId) {
    var st = item.status || "";
    var statusClass = st === "running" ? "is-running" : (st === "idle" ? "is-idle" : "is-missing");
    var text = agentStatusDisplay(item);
    row._name.textContent = item.name || "未命名智能体";
    applyAgentReplyColor(row, item.color || "", item.color_light || item.color || "");
    row._hotkey.textContent = item.hotkey ? hotkeyDisplayText(item.hotkey) : "";
    row._hotkey.hidden = !item.hotkey;
    row._hotkey.title = item.hotkey
      ? ("快捷键 " + hotkeyDisplayText(item.hotkey) + "，按下切到它的聊天窗口")
      : "";
    row._badge.hidden = !(item.id && item.id === state.agents.defaultId);
    var subParts = [];
    if (item.provider_name || item.provider_id) {
      subParts.push(item.provider_name || item.provider_id);
    }
    subParts.push(item.model || "未指定模型");
    row._sub.textContent = subParts.join(" · ");
    row._statusText.textContent = text;
    row._status.className = "agent-side-status " + statusClass;
    row._dot.className = "agent-side-dot " + statusClass;
    row.classList.toggle("is-selected", !!currentAgentId && currentAgentId === item.id);
    row._main.setAttribute("aria-label", "使用智能体 " + (item.name || "") + "（" + text + "）");
    row._main.title = text;
    row._edit.dataset.id = item.id || "";
    row._edit.title = "编辑智能体 " + (item.name || "");
  }

  function renderAgents() {
    if (!agentSideList) {
      return;
    }
    var items = Array.isArray(state.agents.items) ? state.agents.items : [];
    if (agentCount) {
      agentCount.textContent = String(items.length);
    }
    var emptyEl = agentSideList.querySelector(".agent-side-empty");
    if (!items.length) {
      Object.keys(agentRowEls).forEach(function (id) {
        var row = agentRowEls[id];
        if (row && row.parentNode) {
          row.parentNode.removeChild(row);
        }
        delete agentRowEls[id];
      });
      if (!emptyEl) {
        agentSideList.textContent = "";
        emptyEl = makeEl("li", "agent-side-empty", "");
        agentSideList.appendChild(emptyEl);
      }
      emptyEl.textContent = state.agents.loaded
        ? "还没有智能体，点右上角「＋ 添加」"
        : "正在读取智能体…";
      renderChatAgentChip();
      return;
    }
    if (emptyEl && emptyEl.parentNode) {
      emptyEl.parentNode.removeChild(emptyEl);
    }
    var currentAgentId = state.agentFilter || "";
    if (!currentAgentId && state.activeId && activeSession() && activeSession().kind !== "group") {
      currentAgentId = agentForSession(state.activeId);
    }
    var seen = {};
    items.forEach(function (item, idx) {
      var id = item && item.id ? String(item.id) : "";
      if (!id) {
        return;
      }
      seen[id] = true;
      var row = agentRowEls[id];
      if (!row) {
        row = buildAgentRow(id);
        agentRowEls[id] = row;
      }
      updateAgentRow(row, item, currentAgentId);
      var expected = agentSideList.children[idx] || null;
      if (expected !== row) {
        agentSideList.insertBefore(row, expected);
      }
    });
    Object.keys(agentRowEls).forEach(function (id) {
      if (!seen[id]) {
        var row = agentRowEls[id];
        if (row && row.parentNode) {
          row.parentNode.removeChild(row);
        }
        delete agentRowEls[id];
      }
    });
    renderChatAgentChip();
  }

  function loadAgents() {
    if (state.agents.busy) {
      return Promise.resolve();
    }
    state.agents.busy = true;
    state.agents.lastAt = Date.now();
    // T46b：记录请求序号，保存智能体后本地已更新时丢弃更早发出的旧列表响应，避免颜色被旧数据盖回去
    var seq = state.agents.loadSeq;
    return api("/api/agents").then(function (data) {
      var firstLoad = !state.agents.loaded;
      state.agents.busy = false;
      if (seq !== state.agents.loadSeq) {
        return data;
      }
      state.agents.loaded = true;
      state.agents.items = Array.isArray(data.items) ? data.items : [];
      state.agents.defaultId = data.default_id ||
        (state.agents.items.length ? (state.agents.items[0].id || "") : "");
      renderAgents();
      // T33：群成员状态条跟着 /api/agents 的 3 秒轮询更新（名字用改过的新名字）
      renderGroupMemberBar();
      if (firstLoad && state.activeId && activeSession() &&
          activeSession().kind !== "group" && state.messages.length) {
        // 首次拿到智能体名字后把单聊消息头换成真实名字/头像
        renderChat();
      }
      return data;
    }, function (err) {
      state.agents.busy = false;
      state.agents.lastAt = Date.now();
      if (!state.agents.loaded && agentSideList) {
        state.agents.loaded = true;
        var msg = "读取智能体列表失败：" + (err && err.message ? err.message : "网络错误");
        var emptyEl = agentSideList.querySelector(".agent-side-empty");
        if (emptyEl) {
          emptyEl.textContent = msg;
        } else {
          agentSideList.textContent = "";
          agentSideList.appendChild(makeEl("li", "agent-side-empty", msg));
        }
      }
      return null;
    });
  }

  function chooseAgent(agentId) {
    var agent = findAgent(agentId);
    if (!agent) {
      return;
    }
    // T33：点智能体筛选下面的会话列表（它的单聊 + 它参加的群聊），再点一次取消
    if (state.agentFilter === agentId) {
      state.agentFilter = "";
      toast("已显示全部会话");
    } else {
      state.agentFilter = agentId;
      toast("只看「" + (agent.name || "") + "」的单聊和群聊（再点一次取消）");
    }
    renderSessions();
    renderAgents();
    // T46b：选中智能体后自动打开它的第一个对话（与快捷键共用同一条路径）
    switchToAgentChat(agentId);
  }

  function copyInstallHint(text) {
    var done = function () {
      toast("已复制安装命令");
    };
    if (window.navigator && window.navigator.clipboard && window.navigator.clipboard.writeText) {
      window.navigator.clipboard.writeText(text).then(done, function () {
        fallbackCopyText(text, done);
      });
    } else {
      fallbackCopyText(text, done);
    }
  }

  function makeAgentField(labelText, control, wide) {
    var label = makeEl("label", "agent-field" + (wide ? " agent-field-wide" : ""));
    label.appendChild(makeEl("span", "", labelText));
    label.appendChild(control);
    return label;
  }

  function renderCandidates() {
    if (!agentCandidateList) {
      return;
    }
    agentCandidateList.textContent = "";
    var items = state.agents.candidates || [];
    if (!items.length) {
      agentCandidateList.appendChild(makeEl(
        "div",
        "agent-empty",
        "没有可选的命令行 AI，可以点下面的「＋ 自己填一个（手动添加）」。"
      ));
      return;
    }
    items.forEach(function (item) {
      renderCandidateRow(item);
    });
  }

  function renderCandidateRow(item) {
    var cli = item.cli || "";
    var row = makeEl(
      "div",
      "agent-cand-row" + (item.added ? " is-added" : "") + (item.found ? "" : " is-missing")
    );
    row.dataset.cli = cli;
    var main = makeEl("div", "agent-cand-main");
    var head = makeEl("div", "agent-cand-head");
    head.appendChild(makeEl("span", "agent-cand-name", item.name || cli || ""));
    var stateText = item.found
      ? ("已装" + (item.version ? " " + item.version : ""))
      : "没装";
    head.appendChild(makeEl("span", "agent-cand-state" + (item.found ? " is-ok" : ""), stateText));
    if (item.added) {
      head.appendChild(makeEl("span", "agent-side-badge", "已添加"));
    }
    main.appendChild(head);
    if (item.description) {
      main.appendChild(makeEl("div", "agent-cand-desc", item.description));
    }
    if (!item.found) {
      var hint = item.install_hint || "";
      if (hint) {
        var cmdRow = makeEl("div", "agent-cand-cmd-row");
        cmdRow.appendChild(makeEl("code", "agent-cand-cmd", hint));
        var copyBtn = makeEl("button", "task-btn agent-copy-btn", "复制");
        copyBtn.type = "button";
        copyBtn.addEventListener("click", function () {
          copyInstallHint(hint);
        });
        cmdRow.appendChild(copyBtn);
        main.appendChild(cmdRow);
        main.appendChild(makeEl(
          "div",
          "agent-cand-hint",
          "建议安装提示：" + hint + "。装好后重启 agent router，再点「重新检测」或刷新本窗口。"
        ));
      } else {
        main.appendChild(makeEl(
          "div",
          "agent-cand-hint",
          "建议安装提示：没检测到这个命令行 AI，可按官网说明安装后重新检测。"
        ));
      }
    }
    row.appendChild(main);
    var acts = makeEl("div", "agent-cand-acts");
    var addBtn = makeEl("button", "task-btn primary", item.added ? "已添加" : "添加");
    addBtn.type = "button";
    addBtn.disabled = !!item.added;
    addBtn.addEventListener("click", function () {
      openCandidateForm(row, item, addBtn);
    });
    acts.appendChild(addBtn);
    row.appendChild(acts);
    agentCandidateList.appendChild(row);
  }

  function openCandidateForm(row, item, addBtn) {
    var existing = row.querySelector(".agent-cand-form");
    if (existing) {
      existing.parentNode.removeChild(existing);
      addBtn.textContent = "添加";
      return;
    }
    var form = makeEl("div", "agent-cand-form");
    var grid = makeEl("div", "agent-form-grid");

    var nameInput = makeEl("input");
    nameInput.type = "text";
    nameInput.value = item.name || item.cli || "";
    nameInput.autocomplete = "off";
    nameInput.setAttribute("aria-label", "智能体名字");

    var providerSelect = makeEl("select");
    providerSelect.setAttribute("aria-label", "供应商");
    populateProviderSelect(providerSelect, state.agent.providers.current || "");

    var modelInput = makeEl("input");
    modelInput.type = "text";
    modelInput.value = providerDefaultModel(providerSelect.value);
    modelInput.placeholder = "留空就用供应商默认模型";
    modelInput.autocomplete = "off";
    modelInput.setAttribute("aria-label", "模型");
    providerSelect.addEventListener("change", function () {
      modelInput.value = providerDefaultModel(providerSelect.value);
    });

    var keyInput = makeEl("input");
    keyInput.type = "password";
    keyInput.autocomplete = "new-password";
    keyInput.placeholder = "可不填：不填就用该供应商已存的 Key；填了就单独存给这个智能体";
    keyInput.setAttribute("aria-label", "API Key");

    grid.appendChild(makeAgentField("名字", nameInput, false));
    grid.appendChild(makeAgentField("供应商", providerSelect, false));
    grid.appendChild(makeAgentField("模型", modelInput, false));
    grid.appendChild(makeAgentField("API Key（可不填）", keyInput, true));
    form.appendChild(grid);
    form.appendChild(makeEl(
      "div",
      "agent-form-hint",
      "Key 只保存在本机，界面只显示打码；不填就沿用该供应商已存的 Key。"
    ));
    var errorEl = makeEl("div", "agent-form-error");
    form.appendChild(errorEl);

    var actions = makeEl("div", "agent-form-actions");
    var cancelBtn = makeEl("button", "task-btn", "取消");
    cancelBtn.type = "button";
    cancelBtn.addEventListener("click", function () {
      if (form.parentNode) {
        form.parentNode.removeChild(form);
      }
      addBtn.textContent = "添加";
    });
    var saveBtn = makeEl("button", "task-btn primary", "保存");
    saveBtn.type = "button";
    saveBtn.addEventListener("click", function () {
      errorEl.textContent = "";
      var payload = {
        name: nameInput.value.trim(),
        cli: item.cli,
        provider_id: providerSelect.value,
        model: modelInput.value.trim()
      };
      var keyVal = keyInput.value.trim();
      if (keyVal) {
        payload.api_key = keyVal;
      }
      saveBtn.disabled = true;
      cancelBtn.disabled = true;
      saveBtn.textContent = "正在保存…";
      apiJson("/api/agents", "POST", payload).then(function (data) {
        toast("已添加智能体：" + ((data && data.agent && data.agent.name) || payload.name));
        if (form.parentNode) {
          form.parentNode.removeChild(form);
        }
        addBtn.textContent = "添加";
        loadAgents();
        loadCandidates().catch(function () {});
      }, function (err) {
        saveBtn.disabled = false;
        cancelBtn.disabled = false;
        saveBtn.textContent = "保存";
        errorEl.textContent = err && err.message ? err.message : "保存失败";
      });
    });
    actions.appendChild(cancelBtn);
    actions.appendChild(saveBtn);
    form.appendChild(actions);
    row.appendChild(form);
    addBtn.textContent = "收起";
  }

  function loadCandidates() {
    return api("/api/agents/candidates").then(function (data) {
      state.agents.candidates = Array.isArray(data.items) ? data.items : [];
      if (agentAddOverlay && !agentAddOverlay.hidden) {
        renderCandidates();
      }
      return state.agents.candidates;
    });
  }

  function initManualProviderSelect() {
    if (!agentManualProvider) {
      return;
    }
    var current = agentManualProvider.value || "";
    populateProviderSelect(agentManualProvider, current || undefined);
    if (agentManualModel && !agentManualModel.value) {
      agentManualModel.value = providerDefaultModel(agentManualProvider.value);
    }
  }

  function openAddDialog() {
    if (!agentAddOverlay) {
      return;
    }
    agentAddOverlay.hidden = false;
    if (agentManualForm) {
      agentManualForm.hidden = true;
    }
    if (agentManualError) {
      agentManualError.textContent = "";
    }
    if (agentManualKey) {
      agentManualKey.value = "";
    }
    if (agentManualName) {
      agentManualName.value = "";
    }
    if (agentManualCommand) {
      agentManualCommand.value = "";
    }
    if (agentManualModel) {
      agentManualModel.value = "";
    }
    if (agentCandidateList) {
      agentCandidateList.textContent = "";
      agentCandidateList.appendChild(makeEl("div", "agent-empty", "正在检测本机命令行 AI…"));
    }
    var settingsPromise = loadProviderPresets();
    Promise.all([api("/api/agents/candidates"), settingsPromise]).then(function (results) {
      var data = results[0] || {};
      state.agents.candidates = Array.isArray(data.items) ? data.items : [];
      renderCandidates();
      if (agentManualForm && !agentManualForm.hidden) {
        initManualProviderSelect();
      }
    }, function (err) {
      if (agentCandidateList) {
        agentCandidateList.textContent = "";
        agentCandidateList.appendChild(makeEl(
          "div",
          "agent-empty",
          "读取候选 CLI 列表失败：" + (err && err.message ? err.message : "网络错误")
        ));
      }
    });
  }

  function closeAddDialog() {
    if (!agentAddOverlay) {
      return;
    }
    agentAddOverlay.hidden = true;
    if (agentCandidateList) {
      agentCandidateList.textContent = "";
    }
    if (agentManualForm) {
      agentManualForm.hidden = true;
    }
    if (agentManualKey) {
      agentManualKey.value = "";
    }
    if (agentManualError) {
      agentManualError.textContent = "";
    }
    if (agentManualSaveBtn) {
      agentManualSaveBtn.disabled = false;
      agentManualSaveBtn.textContent = "保存";
    }
  }

  function saveManualAgent() {
    if (!agentManualSaveBtn) {
      return;
    }
    agentManualError.textContent = "";
    var payload = {
      name: agentManualName.value.trim(),
      cli: "custom",
      command: agentManualCommand.value.trim(),
      provider_id: agentManualProvider.value,
      model: agentManualModel.value.trim()
    };
    var keyVal = agentManualKey.value.trim();
    if (keyVal) {
      payload.api_key = keyVal;
    }
    agentManualSaveBtn.disabled = true;
    var oldText = agentManualSaveBtn.textContent;
    agentManualSaveBtn.textContent = "正在保存…";
    apiJson("/api/agents", "POST", payload).then(function (data) {
      agentManualSaveBtn.disabled = false;
      agentManualSaveBtn.textContent = oldText;
      toast("已添加智能体：" + ((data && data.agent && data.agent.name) || payload.name));
      closeAddDialog();
      loadAgents();
    }, function (err) {
      agentManualSaveBtn.disabled = false;
      agentManualSaveBtn.textContent = oldText;
      agentManualError.textContent = err && err.message ? err.message : "保存失败";
    });
  }

  // T46：智能体快捷键——校验规范化、显示、录制与触发
  var HOTKEY_FORMAT_ERROR_ZH = "快捷键要带修饰键，例如 Alt+1 或 Ctrl+Shift+K";
  var HOTKEY_MODIFIER_ORDER = ["Ctrl", "Alt", "Shift", "Meta"];

  // 规范化规则和后端一致：修饰键按 Ctrl+Alt+Shift+Meta 排序，主键大写。
  // 空值表示没设；不合法（缺修饰键、主键不是 A-Z / 0-9 / F1-F12 等）返回空字符串。
  function normalizeHotkeyString(raw) {
    var value = String(raw == null ? "" : raw).trim();
    if (!value) {
      return "";
    }
    var aliases = {
      ctrl: "Ctrl", control: "Ctrl",
      alt: "Alt", option: "Alt", opt: "Alt",
      shift: "Shift",
      meta: "Meta", cmd: "Meta", command: "Meta", "⌘": "Meta"
    };
    var parts = value.split("+");
    var mods = {};
    var mainKey = "";
    for (var i = 0; i < parts.length; i += 1) {
      var token = String(parts[i] || "").trim();
      if (!token) {
        return "";
      }
      var lower = token.toLowerCase();
      if (Object.prototype.hasOwnProperty.call(aliases, lower)) {
        mods[aliases[lower]] = true;
        continue;
      }
      if (mainKey) {
        return "";
      }
      var upper = token.toUpperCase();
      if (!/^(?:[A-Z0-9]|F(?:[1-9]|1[0-2]))$/.test(upper)) {
        return "";
      }
      mainKey = upper;
    }
    if (!mainKey) {
      return "";
    }
    var ordered = [];
    HOTKEY_MODIFIER_ORDER.forEach(function (mod) {
      if (mods[mod]) {
        ordered.push(mod);
      }
    });
    if (!ordered.length) {
      return "";
    }
    ordered.push(mainKey);
    return ordered.join("+");
  }

  function isMacPlatform() {
    try {
      var nav = window.navigator || {};
      var platform = String(nav.platform || "");
      var ua = String(nav.userAgent || "");
      return /Mac|iPhone|iPad|iPod/i.test(platform) || /Mac OS X/i.test(ua);
    } catch (e) {
      return false;
    }
  }

  // 显示文案：Mac 上把 Meta 显示成 ⌘，其余保持规范化后的键位
  function hotkeyDisplayText(hotkey) {
    var canonical = normalizeHotkeyString(hotkey);
    if (!canonical) {
      return "";
    }
    if (!isMacPlatform()) {
      return canonical;
    }
    return canonical.split("+").map(function (part) {
      return part === "Meta" ? "⌘" : part;
    }).join("+");
  }

  function parseHotkeySpec(hotkey) {
    var canonical = normalizeHotkeyString(hotkey);
    if (!canonical) {
      return null;
    }
    var spec = { ctrl: false, alt: false, shift: false, meta: false, key: "" };
    var parts = canonical.split("+");
    for (var i = 0; i < parts.length; i += 1) {
      var part = parts[i];
      if (part === "Ctrl") { spec.ctrl = true; }
      else if (part === "Alt") { spec.alt = true; }
      else if (part === "Shift") { spec.shift = true; }
      else if (part === "Meta") { spec.meta = true; }
      else { spec.key = part; }
    }
    return spec.key ? spec : null;
  }

  // 从键盘事件里取主键：优先用 code，避免按住 Shift 时数字变成符号或键盘布局不同
  function hotkeyEventMainKey(event) {
    if (!event) {
      return "";
    }
    var code = String(event.code || "");
    var codeLetter = /^Key([A-Z])$/.exec(code);
    if (codeLetter) {
      return codeLetter[1];
    }
    var codeDigit = /^Digit([0-9])$/.exec(code);
    if (codeDigit) {
      return codeDigit[1];
    }
    var codeFn = /^F([1-9]|1[0-2])$/.exec(code);
    if (codeFn) {
      return "F" + codeFn[1];
    }
    var key = String(event.key || "");
    var fnKey = /^f([1-9]|1[0-2])$/i.exec(key);
    if (fnKey) {
      return "F" + fnKey[1];
    }
    if (/^[a-zA-Z0-9]$/.test(key)) {
      return key.toUpperCase();
    }
    return "";
  }

  // 精确匹配：修饰键必须完全一致（多按住或没按住都不算），主键也必须一致
  function hotkeyMatchesEvent(spec, event) {
    if (!spec || !event) {
      return false;
    }
    if (!!event.ctrlKey !== spec.ctrl) {
      return false;
    }
    if (!!event.altKey !== spec.alt) {
      return false;
    }
    if (!!event.shiftKey !== spec.shift) {
      return false;
    }
    if (!!event.metaKey !== spec.meta) {
      return false;
    }
    var mainKey = hotkeyEventMainKey(event);
    return !!mainKey && mainKey === spec.key;
  }

  function findAgentByHotkey(event) {
    var items = Array.isArray(state.agents.items) ? state.agents.items : [];
    for (var i = 0; i < items.length; i += 1) {
      var item = items[i];
      if (!item || !item.id) {
        continue;
      }
      var spec = parseHotkeySpec(item.hotkey);
      if (hotkeyMatchesEvent(spec, event)) {
        return item;
      }
    }
    return null;
  }

  function hasOpenWorkbenchModal() {
    if (state.palette.open) {
      return true;
    }
    try {
      return !!document.querySelector(".modal-backdrop:not([hidden])");
    } catch (e) {
      return false;
    }
  }

  // T46b：按当前会话列表顺序取该智能体最上面那条非群聊会话
  // （会话列表把群聊置顶，其余保持 state.sessions 的原顺序）
  function agentFirstSession(agentId) {
    var list = Array.isArray(state.sessions) ? state.sessions : [];
    for (var i = 0; i < list.length; i += 1) {
      var session = list[i];
      if (!session || !session.id || session.kind === "group") {
        continue;
      }
      if (agentForSession(session.id) !== agentId) {
        continue;
      }
      return session;
    }
    return null;
  }

  function focusMessageInput() {
    if (!messageInput) {
      return;
    }
    try {
      messageInput.focus();
    } catch (e) {
      /* 某些环境下聚焦失败，忽略 */
    }
  }

  // T46b：切到某个智能体的聊天窗口：当前就是它就保持不动；有会话选列表最上面那条；没有会话直接新建
  // 左侧点选智能体和 T46 快捷键都走这里，共用同一套行为
  function switchToAgentChat(agentId) {
    var active = activeSession();
    if (active && active.kind !== "group" && agentForSession(active.id) === agentId) {
      if (state.view !== "chat") {
        setView("chat");
      }
      focusMessageInput();
      return;
    }
    var first = agentFirstSession(agentId);
    if (first) {
      selectSession(first.id);
      if (state.view !== "chat") {
        setView("chat");
      }
      focusMessageInput();
      return;
    }
    // 不弹选智能体的遮罩，直接复用现有新建会话路径
    if (state.agents.hotkeyBusy) {
      return;
    }
    state.agents.hotkeyBusy = true;
    createSessionRemote(agentId).then(function () {
      state.agents.hotkeyBusy = false;
      if (state.view !== "chat") {
        setView("chat");
      }
      focusMessageInput();
    }).catch(function (err) {
      state.agents.hotkeyBusy = false;
      toast("新建会话失败：" + (err && err.message ? err.message : "网络错误"));
    });
  }

  function triggerAgentHotkey(item) {
    if (!item || !item.id) {
      return;
    }
    switchToAgentChat(String(item.id));
  }

  // T46：全局键盘监听。只在工作台窗口聚焦时生效——跨平台系统级热键（窗口不在前台也监听）
  // 需要额外权限，本次不做。在输入框里打字时也能触发（快捷键都带修饰键不冲突），
  // 但模态弹窗打开、正在录制快捷键或命令面板打开时不触发。
  function agentHotkeyKeydown(event) {
    if (!event) {
      return;
    }
    if (event.repeat) {
      return;
    }
    if (state.agents.editHotkeyRecording || state.agents.hotkeyBusy || hasOpenWorkbenchModal()) {
      return;
    }
    var item = findAgentByHotkey(event);
    if (!item) {
      return;
    }
    // 阻止浏览器默认行为（例如 Ctrl+1 在 Mac 浏览器切标签页），也别让其它快捷键再处理
    event.preventDefault();
    if (event.stopPropagation) {
      event.stopPropagation();
    }
    if (event.stopImmediatePropagation) {
      event.stopImmediatePropagation();
    }
    triggerAgentHotkey(item);
  }

  function renderEditHotkey() {
    if (!agentEditHotkey) {
      return;
    }
    if (state.agents.editHotkeyRecording) {
      agentEditHotkey.value = "请按下快捷键…";
      agentEditHotkey.classList.add("is-recording");
      return;
    }
    agentEditHotkey.classList.remove("is-recording");
    agentEditHotkey.value = state.agents.editHotkey
      ? hotkeyDisplayText(state.agents.editHotkey)
      : "未设置";
  }

  function stopHotkeyRecording() {
    state.agents.editHotkeyRecording = false;
    renderEditHotkey();
  }

  function startHotkeyRecording() {
    state.agents.editHotkeyRecording = true;
    if (agentEditError) {
      agentEditError.textContent = "";
    }
    renderEditHotkey();
  }

  function initAgentHotkeyInput() {
    if (!agentEditHotkey) {
      return;
    }
    agentEditHotkey.addEventListener("click", function () {
      if (!state.agents.editHotkeyRecording) {
        startHotkeyRecording();
      }
    });
    agentEditHotkey.addEventListener("keydown", function (event) {
      if (!state.agents.editHotkeyRecording) {
        return;
      }
      event.preventDefault();
      event.stopPropagation();
      if (event.key === "Escape") {
        // Esc 取消录制，保留原来的快捷键
        stopHotkeyRecording();
        return;
      }
      if (event.key === "Control" || event.key === "Shift" || event.key === "Alt" || event.key === "Meta") {
        // 只按住了修饰键，继续等主键
        return;
      }
      var mainKey = hotkeyEventMainKey(event);
      var mods = [];
      if (event.ctrlKey) { mods.push("Ctrl"); }
      if (event.altKey) { mods.push("Alt"); }
      if (event.shiftKey) { mods.push("Shift"); }
      if (event.metaKey) { mods.push("Meta"); }
      if (mainKey) {
        mods.push(mainKey);
      }
      var next = normalizeHotkeyString(mods.join("+"));
      if (!next) {
        if (agentEditError) {
          agentEditError.textContent = HOTKEY_FORMAT_ERROR_ZH;
        }
        return;
      }
      state.agents.editHotkey = next;
      state.agents.editHotkeyRecording = false;
      if (agentEditError) {
        agentEditError.textContent = "";
      }
      renderEditHotkey();
    });
    if (agentEditHotkeyClearBtn) {
      agentEditHotkeyClearBtn.addEventListener("click", function () {
        state.agents.editHotkey = "";
        state.agents.editHotkeyRecording = false;
        if (agentEditError) {
          agentEditError.textContent = "";
        }
        renderEditHotkey();
      });
    }
    renderEditHotkey();
  }

  // T45：回复颜色选择器（预设色块 + 自定义取色 + 恢复默认）
  function renderEditColorPicker() {
    var current = String(state.agents.editColor || "").toLowerCase();
    if (agentEditColorSwatches) {
      var buttons = agentEditColorSwatches.querySelectorAll(".agent-color-swatch");
      for (var i = 0; i < buttons.length; i += 1) {
        var swatchColor = String(buttons[i].dataset.color || "").toLowerCase();
        var selected = !!current && swatchColor === current;
        buttons[i].classList.toggle("is-selected", selected);
        buttons[i].setAttribute("aria-pressed", selected ? "true" : "false");
      }
    }
    if (agentEditColor) {
      agentEditColor.value = current || AGENT_REPLY_COLOR_PRESETS[0];
    }
    if (agentEditColorValue) {
      agentEditColorValue.textContent = current ? ("当前：" + current) : "当前：默认";
    }
  }

  function setEditColor(value) {
    var next = String(value || "").trim().toLowerCase();
    state.agents.editColor = next;
    renderEditColorPicker();
  }

  function initAgentColorPicker() {
    if (!agentEditColorSwatches) {
      return;
    }
    agentEditColorSwatches.textContent = "";
    AGENT_REPLY_COLOR_PRESETS.forEach(function (color) {
      var btn = makeEl("button", "agent-color-swatch");
      btn.type = "button";
      btn.dataset.color = color;
      btn.style.backgroundColor = color;
      btn.title = color;
      btn.setAttribute("aria-label", "使用颜色 " + color);
      btn.setAttribute("aria-pressed", "false");
      btn.addEventListener("click", function () {
        setEditColor(color);
      });
      agentEditColorSwatches.appendChild(btn);
    });
    if (agentEditColor) {
      agentEditColor.addEventListener("input", function () {
        setEditColor(agentEditColor.value);
      });
      agentEditColor.addEventListener("change", function () {
        setEditColor(agentEditColor.value);
      });
    }
    if (agentEditColorResetBtn) {
      agentEditColorResetBtn.addEventListener("click", function () {
        setEditColor("");
      });
    }
    renderEditColorPicker();
  }

  // ---------- T48 MCP 服务器管理（设置页列表 / 表单 / 测试） ----------

  function mcpTransportText(transport) {
    return transport === "http" ? "HTTP" : "stdio";
  }

  function loadMcpServers() {
    return api("/api/mcp/servers").then(function (data) {
      var list = data && Array.isArray(data.servers)
        ? data.servers
        : (data && Array.isArray(data.items) ? data.items : []);
      state.mcp.servers = list;
      state.mcp.loaded = true;
      renderMcpServers();
      if (agentEditOverlay && !agentEditOverlay.hidden) {
        renderEditMcpList();
      }
      return list;
    }, function (err) {
      state.mcp.loaded = true;
      if (mcpServerList) {
        mcpServerList.textContent = "";
        mcpServerList.appendChild(makeEl(
          "div",
          "agent-empty",
          "读取 MCP 服务器失败：" + (err && err.message ? err.message : "网络错误")
        ));
      }
      return [];
    });
  }

  function syncMcpTransportFields() {
    var isHttp = !!(mcpTransport && mcpTransport.value === "http");
    if (mcpCommandField) {
      mcpCommandField.hidden = isHttp;
    }
    if (mcpArgsField) {
      mcpArgsField.hidden = isHttp;
    }
    if (mcpEnvField) {
      mcpEnvField.hidden = isHttp;
    }
    if (mcpUrlField) {
      mcpUrlField.hidden = !isHttp;
    }
    if (mcpFormHint) {
      mcpFormHint.textContent = isHttp
        ? "HTTP 会直接 POST 到上面的 URL；响应可以是 JSON，也可以是 SSE（data: 行）。"
        : "stdio 会按「命令 + 参数」启动子进程，用 stdin/stdout 每行一条 JSON 走 MCP 协议。";
    }
  }

  function parseMcpArgsText() {
    var raw = mcpArgs ? String(mcpArgs.value || "").trim() : "";
    if (!raw) {
      return [];
    }
    if (raw.charAt(0) === "[") {
      try {
        var parsed = JSON.parse(raw);
        if (!Array.isArray(parsed)) {
          throw new Error("not array");
        }
        return parsed.map(function (item) {
          return String(item);
        });
      } catch (e) {
        throw new Error('参数 JSON 数组格式不对，例如 ["-y", "包名"]');
      }
    }
    return raw.split(/\r?\n/).map(function (line) {
      return line.trim();
    }).filter(function (line) {
      return !!line;
    });
  }

  function parseMcpEnvText() {
    var raw = mcpEnv ? String(mcpEnv.value || "").trim() : "";
    if (!raw) {
      return {};
    }
    var parsed;
    try {
      parsed = JSON.parse(raw);
    } catch (e) {
      throw new Error('环境变量必须是 JSON 对象，例如 {"KEY": "值"}');
    }
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      throw new Error('环境变量必须是 JSON 对象，例如 {"KEY": "值"}');
    }
    return parsed;
  }

  function openMcpForm(server) {
    if (!mcpFormBox) {
      return;
    }
    var item = server && typeof server === "object" ? server : null;
    state.mcp.editingId = item && item.id ? String(item.id) : "";
    mcpFormBox.hidden = false;
    if (mcpFormTitle) {
      mcpFormTitle.textContent = item ? "编辑 MCP 服务器" : "新建 MCP 服务器";
    }
    if (mcpName) {
      mcpName.value = item ? String(item.name || "") : "";
    }
    if (mcpTransport) {
      mcpTransport.value = item && item.transport === "http" ? "http" : "stdio";
    }
    if (mcpCommand) {
      mcpCommand.value = item ? String(item.command || "") : "";
    }
    if (mcpArgs) {
      mcpArgs.value = item && Array.isArray(item.args) ? item.args.map(String).join("\n") : "";
    }
    if (mcpEnv) {
      var envObj = item && item.env && typeof item.env === "object" && !Array.isArray(item.env)
        ? item.env
        : {};
      mcpEnv.value = Object.keys(envObj).length ? JSON.stringify(envObj, null, 2) : "";
    }
    if (mcpUrl) {
      mcpUrl.value = item ? String(item.url || "") : "";
    }
    if (mcpEnabled) {
      mcpEnabled.checked = item ? item.enabled !== false : true;
    }
    if (mcpFormError) {
      mcpFormError.textContent = "";
    }
    if (mcpSaveBtn) {
      mcpSaveBtn.disabled = false;
      mcpSaveBtn.textContent = "保存";
    }
    syncMcpTransportFields();
  }

  function closeMcpForm() {
    state.mcp.editingId = "";
    if (mcpFormBox) {
      mcpFormBox.hidden = true;
    }
    if (mcpFormError) {
      mcpFormError.textContent = "";
    }
    if (mcpSaveBtn) {
      mcpSaveBtn.disabled = false;
      mcpSaveBtn.textContent = "保存";
    }
  }

  function saveMcpServer() {
    if (!mcpName || !mcpTransport) {
      return;
    }
    if (mcpFormError) {
      mcpFormError.textContent = "";
    }
    var payload;
    try {
      payload = {
        name: mcpName.value.trim(),
        transport: mcpTransport.value === "http" ? "http" : "stdio",
        command: mcpCommand ? mcpCommand.value.trim() : "",
        args: parseMcpArgsText(),
        env: parseMcpEnvText(),
        url: mcpUrl ? mcpUrl.value.trim() : "",
        enabled: !!(mcpEnabled && mcpEnabled.checked)
      };
    } catch (err) {
      if (mcpFormError) {
        mcpFormError.textContent = err && err.message ? err.message : "表单填写不对";
      }
      return;
    }
    if (!payload.name) {
      if (mcpFormError) {
        mcpFormError.textContent = "请填写 MCP 服务器名字";
      }
      return;
    }
    var editingId = state.mcp.editingId || "";
    if (mcpSaveBtn) {
      mcpSaveBtn.disabled = true;
      mcpSaveBtn.textContent = "正在保存…";
    }
    var request = editingId
      ? apiJson("/api/mcp/servers/" + encodeURIComponent(editingId), "PATCH", payload)
      : apiJson("/api/mcp/servers", "POST", payload);
    request.then(function (data) {
      if (mcpSaveBtn) {
        mcpSaveBtn.disabled = false;
        mcpSaveBtn.textContent = "保存";
      }
      var savedName = data && data.server && data.server.name ? data.server.name : payload.name;
      toast((editingId ? "已保存 MCP 服务器：" : "已新建 MCP 服务器：") + savedName);
      closeMcpForm();
      loadMcpServers();
    }, function (err) {
      if (mcpSaveBtn) {
        mcpSaveBtn.disabled = false;
        mcpSaveBtn.textContent = "保存";
      }
      if (mcpFormError) {
        mcpFormError.textContent = err && err.message ? err.message : "保存失败";
      }
    });
  }

  function renderMcpServers() {
    if (!mcpServerList) {
      return;
    }
    var servers = state.mcp.servers || [];
    if (mcpStateEl) {
      mcpStateEl.textContent = String(servers.length) + " 个";
    }
    mcpServerList.textContent = "";
    if (!servers.length) {
      mcpServerList.appendChild(makeEl(
        "div",
        "agent-empty",
        state.mcp.loaded ? "还没有 MCP 服务器，点「＋ 新建 MCP 服务器」添加一个。" : "正在读取 MCP 服务器…"
      ));
      return;
    }
    servers.forEach(function (server) {
      var enabled = server.enabled !== false;
      var row = makeEl("div", "mcp-server-row" + (enabled ? "" : " is-disabled"));
      var head = makeEl("div", "mcp-server-head");
      head.appendChild(makeEl("span", "mcp-server-name", String(server.name || server.id || "")));
      head.appendChild(makeEl("span", "mcp-server-badge", mcpTransportText(server.transport)));
      var stateText = !enabled
        ? "已停用"
        : (server.error ? "连接失败" : (Number(server.tool_count) || 0) + " 个工具");
      var stateClass = !enabled ? "is-off" : (server.error ? "is-fail" : "is-ok");
      head.appendChild(makeEl("span", "mcp-server-state " + stateClass, stateText));
      row.appendChild(head);

      var target = server.transport === "http"
        ? String(server.url || "（没有填 URL）")
        : [String(server.command || "")].concat(
          Array.isArray(server.args) ? server.args.map(String) : []
        ).filter(function (part) {
          return !!part;
        }).join(" ") || "（没有填命令）";
      row.appendChild(makeEl("div", "mcp-server-target", target));
      if (server.error) {
        row.appendChild(makeEl("div", "mcp-server-error", String(server.error)));
      }

      var actions = makeEl("div", "mcp-server-actions");
      var toggleLabel = makeEl("label", "remote-check mcp-server-toggle");
      var toggle = document.createElement("input");
      toggle.type = "checkbox";
      toggle.checked = enabled;
      toggle.setAttribute("aria-label", "启用 MCP 服务器 " + (server.name || ""));
      toggle.addEventListener("change", function () {
        toggle.disabled = true;
        apiJson(
          "/api/mcp/servers/" + encodeURIComponent(server.id),
          "PATCH",
          { enabled: toggle.checked }
        ).then(function () {
          toast(toggle.checked ? "已启用 MCP 服务器" : "已停用 MCP 服务器");
          loadMcpServers();
        }, function (err) {
          toggle.disabled = false;
          toggle.checked = !toggle.checked;
          toast("切换失败：" + (err && err.message ? err.message : "网络错误"));
        });
      });
      toggleLabel.appendChild(toggle);
      toggleLabel.appendChild(makeEl("span", "", enabled ? "启用" : "停用"));
      actions.appendChild(toggleLabel);

      var testBtn = makeEl("button", "task-btn", "测试");
      testBtn.type = "button";
      testBtn.dataset.action = "test";
      var editBtn = makeEl("button", "task-btn", "编辑");
      editBtn.type = "button";
      editBtn.dataset.action = "edit";
      var delBtn = makeEl("button", "task-btn danger", "删除");
      delBtn.type = "button";
      delBtn.dataset.action = "delete";
      actions.appendChild(testBtn);
      actions.appendChild(editBtn);
      actions.appendChild(delBtn);
      row.appendChild(actions);

      var resultEl = makeEl("div", "mcp-server-result");
      row.appendChild(resultEl);

      testBtn.addEventListener("click", function () {
        testBtn.disabled = true;
        resultEl.className = "mcp-server-result";
        resultEl.textContent = "正在测试连接…";
        apiJson(
          "/api/mcp/servers/" + encodeURIComponent(server.id) + "/test",
          "POST",
          {}
        ).then(function (data) {
          testBtn.disabled = false;
          resultEl.textContent = "";
          if (data && data.ok) {
            resultEl.className = "mcp-server-result is-ok";
            var tools = Array.isArray(data.tools) ? data.tools : [];
            resultEl.appendChild(makeEl(
              "div",
              "mcp-test-head",
              data.message || ("连接成功，共 " + tools.length + " 个工具")
            ));
            if (!tools.length) {
              resultEl.appendChild(makeEl("div", "mcp-test-empty", "（这个服务器没有提供工具）"));
            }
            tools.forEach(function (tool) {
              var line = makeEl("div", "mcp-test-tool");
              line.appendChild(makeEl("span", "mcp-test-tool-name", String(tool.name || "")));
              line.appendChild(makeEl(
                "span",
                "mcp-test-tool-desc",
                tool.description ? ("：" + String(tool.description)) : "：（没有说明）"
              ));
              resultEl.appendChild(line);
            });
          } else {
            resultEl.className = "mcp-server-result is-fail";
            resultEl.textContent = (data && (data.error || data.message)) || "连接失败";
          }
        }, function (err) {
          testBtn.disabled = false;
          resultEl.className = "mcp-server-result is-fail";
          resultEl.textContent = "测试失败：" + (err && err.message ? err.message : "网络错误");
        });
      });

      editBtn.addEventListener("click", function () {
        openMcpForm(server);
      });

      delBtn.addEventListener("click", function () {
        if (!window.confirm("确定删除 MCP 服务器「" + (server.name || "") + "」吗？")) {
          return;
        }
        delBtn.disabled = true;
        api("/api/mcp/servers/" + encodeURIComponent(server.id), { method: "DELETE" }).then(function () {
          toast("已删除 MCP 服务器");
          if (state.mcp.editingId === server.id) {
            closeMcpForm();
          }
          loadMcpServers();
        }, function (err) {
          delBtn.disabled = false;
          toast("删除失败：" + (err && err.message ? err.message : "网络错误"));
        });
      });

      mcpServerList.appendChild(row);
    });
  }

  function renderEditMcpList() {
    if (!agentEditMcpList) {
      return;
    }
    agentEditMcpList.textContent = "";
    var servers = state.mcp.servers || [];
    if (!servers.length) {
      agentEditMcpList.appendChild(makeEl(
        "div",
        "agent-form-hint",
        "还没有 MCP 服务器，可到设置页「MCP 服务器」里添加。"
      ));
      return;
    }
    servers.forEach(function (server) {
      var id = String(server.id || "");
      if (!id) {
        return;
      }
      var item = makeEl("label", "agent-mcp-item");
      var cb = document.createElement("input");
      cb.type = "checkbox";
      cb.value = id;
      cb.checked = (state.agents.editMcpIds || []).indexOf(id) >= 0;
      cb.addEventListener("change", function () {
        var ids = Array.isArray(state.agents.editMcpIds) ? state.agents.editMcpIds.slice() : [];
        var idx = ids.indexOf(id);
        if (cb.checked && idx < 0) {
          ids.push(id);
        } else if (!cb.checked && idx >= 0) {
          ids.splice(idx, 1);
        }
        state.agents.editMcpIds = ids;
      });
      item.appendChild(cb);
      item.appendChild(makeEl("span", "agent-mcp-name", String(server.name || id)));
      var metaParts = [mcpTransportText(server.transport)];
      if (server.enabled === false) {
        metaParts.push("已停用");
      } else if (server.error) {
        metaParts.push("连接失败");
      } else {
        metaParts.push((Number(server.tool_count) || 0) + " 个工具");
      }
      item.appendChild(makeEl("span", "agent-mcp-meta", metaParts.join(" · ")));
      agentEditMcpList.appendChild(item);
    });
  }

  function openEditDialog(agentId) {
    var item = findAgent(agentId);
    if (!item || !agentEditOverlay) {
      return;
    }
    state.agents.editingId = agentId;
    agentEditOverlay.hidden = false;
    agentEditSub.textContent = item.cli_name ? ("类型：" + item.cli_name) : "";
    agentEditName.value = item.name || "";
    state.agents.editColor = String(item.color || "").toLowerCase();
    renderEditColorPicker();
    state.agents.editHotkey = normalizeHotkeyString(item.hotkey) || String(item.hotkey || "");
    state.agents.editHotkeyRecording = false;
    renderEditHotkey();
    state.agents.editMcpIds = Array.isArray(item.mcp_ids) ? item.mcp_ids.slice() : [];
    renderEditMcpList();
    loadMcpServers().then(function () {
      if (state.agents.editingId === agentId && agentEditOverlay && !agentEditOverlay.hidden) {
        renderEditMcpList();
      }
    });
    agentEditModel.value = item.model || "";
    agentEditKey.value = "";
    agentEditKeyMasked.textContent = "当前 Key：" + (
      item.has_key ? (item.key_masked || "已设置（打码显示）") : "未设置"
    );
    agentEditTestResult.textContent = "";
    agentEditTestResult.className = "agent-result";
    agentEditError.textContent = "";
    agentEditDeleteBtn.disabled = false;
    agentEditSaveBtn.disabled = false;
    agentEditTestBtn.disabled = false;
    populateProviderSelect(agentEditProvider, item.provider_id || (state.agent.providers.current || ""));
    loadProviderPresets().then(function () {
      if (state.agents.editingId !== agentId || agentEditOverlay.hidden) {
        return;
      }
      var current = agentEditProvider.value || item.provider_id || "";
      populateProviderSelect(agentEditProvider, current);
    });
  }

  function closeEditDialog() {
    if (!agentEditOverlay) {
      return;
    }
    agentEditOverlay.hidden = true;
    state.agents.editingId = "";
    state.agents.editColor = "";
    state.agents.editHotkey = "";
    state.agents.editHotkeyRecording = false;
    state.agents.editMcpIds = [];
    renderEditHotkey();
    if (agentEditKey) {
      agentEditKey.value = "";
    }
    if (agentEditKeyMasked) {
      agentEditKeyMasked.textContent = "";
    }
    if (agentEditTestResult) {
      agentEditTestResult.textContent = "";
      agentEditTestResult.className = "agent-result";
    }
    if (agentEditError) {
      agentEditError.textContent = "";
    }
    if (agentEditSaveBtn) {
      agentEditSaveBtn.disabled = false;
      agentEditSaveBtn.textContent = "保存";
    }
    if (agentEditDeleteBtn) {
      agentEditDeleteBtn.disabled = false;
    }
    if (agentEditTestBtn) {
      agentEditTestBtn.disabled = false;
    }
  }

  // T46b：把保存接口返回的最新智能体合并进 state.agents.items（随后调用方立刻重画界面）
  function mergeSavedAgentLocally(updated) {
    if (!updated || !updated.id) {
      return;
    }
    var items = Array.isArray(state.agents.items) ? state.agents.items : [];
    var replaced = false;
    for (var i = 0; i < items.length; i += 1) {
      if (items[i] && items[i].id === updated.id) {
        items[i] = updated;
        replaced = true;
        break;
      }
    }
    if (!replaced) {
      items.push(updated);
    }
    state.agents.items = items;
    // 让保存前已经发出、还没回来的旧 /api/agents 响应失效
    state.agents.loadSeq = (state.agents.loadSeq || 0) + 1;
    state.agents.loaded = true;
  }

  function saveEditAgent() {
    var id = state.agents.editingId;
    if (!id || !agentEditSaveBtn) {
      return;
    }
    agentEditError.textContent = "";
    var payload = {
      name: agentEditName.value.trim(),
      provider_id: agentEditProvider.value,
      model: agentEditModel.value.trim(),
      // 空字符串 = 恢复默认色，保存时随其它字段一起提交
      color: state.agents.editColor || "",
      // T46：空字符串 = 清空快捷键，跟着其它字段一起提交
      hotkey: state.agents.editHotkey || "",
      // T48：勾选的 MCP 服务器 id 数组
      mcp_ids: Array.isArray(state.agents.editMcpIds) ? state.agents.editMcpIds.slice() : []
    };
    var keyVal = agentEditKey.value.trim();
    if (keyVal) {
      payload.api_key = keyVal;
    }
    agentEditSaveBtn.disabled = true;
    agentEditSaveBtn.textContent = "正在保存…";
    apiJson("/api/agents/" + encodeURIComponent(id), "PATCH", payload).then(function (data) {
      toast("已保存智能体：" + ((data && data.agent && data.agent.name) || payload.name));
      // T46b：先把接口返回的最新智能体写回本地，立刻按新颜色重画左栏、当前对话和智能体标签，
      // 保存/恢复默认后不用刷新页面就能看到颜色变化
      mergeSavedAgentLocally(data && data.agent);
      renderAgents();
      renderChat();
      closeEditDialog();
      loadAgents();
    }, function (err) {
      agentEditSaveBtn.disabled = false;
      agentEditSaveBtn.textContent = "保存";
      agentEditError.textContent = err && err.message ? err.message : "保存失败";
    });
  }

  function testEditAgent() {
    var id = state.agents.editingId;
    if (!id || !agentEditTestBtn) {
      return;
    }
    agentEditError.textContent = "";
    agentEditTestBtn.disabled = true;
    agentEditTestResult.textContent = "正在测试连通…";
    agentEditTestResult.className = "agent-result";
    apiJson("/api/agents/" + encodeURIComponent(id) + "/test", "POST", {}).then(function (data) {
      agentEditTestBtn.disabled = false;
      var ok = !!(data && data.ok);
      agentEditTestResult.textContent = (data && data.message) ? data.message : (ok ? "连接成功" : "连接失败");
      agentEditTestResult.className = "agent-result " + (ok ? "is-ok" : "is-fail");
    }, function (err) {
      agentEditTestBtn.disabled = false;
      agentEditTestResult.textContent = "测试失败：" + (err && err.message ? err.message : "网络错误");
      agentEditTestResult.className = "agent-result is-fail";
    });
  }

  function deleteEditAgent() {
    var id = state.agents.editingId;
    if (!id || !agentEditDeleteBtn) {
      return;
    }
    var item = findAgent(id);
    var name = item && item.name ? item.name : "";
    if (!window.confirm("确定删除智能体「" + name + "」吗？它的单独 Key 也会一起删除。")) {
      return;
    }
    agentEditError.textContent = "";
    agentEditDeleteBtn.disabled = true;
    api("/api/agents/" + encodeURIComponent(id), { method: "DELETE" }).then(function () {
      Object.keys(state.sessionAgents || {}).forEach(function (sid) {
        if (state.sessionAgents[sid] === id) {
          delete state.sessionAgents[sid];
        }
      });
      saveSessionAgents();
      toast("已删除智能体");
      closeEditDialog();
      loadAgents();
      renderChat();
    }, function (err) {
      agentEditDeleteBtn.disabled = false;
      agentEditError.textContent = err && err.message ? err.message : "删除失败";
    });
  }

  if (agentSidebarToggle && agentSidebarBody) {
    agentSidebarToggle.addEventListener("click", function () {
      var nowHidden = !agentSidebarBody.hidden;
      agentSidebarBody.hidden = nowHidden;
      agentSidebarToggle.setAttribute("aria-expanded", nowHidden ? "false" : "true");
      var caret = agentSidebarToggle.querySelector(".agent-side-caret");
      if (caret) {
        caret.textContent = nowHidden ? "▸" : "▾";
      }
    });
  }
  if (agentAddBtn) {
    agentAddBtn.addEventListener("click", openAddDialog);
  }
  if (agentAddCloseBtn) {
    agentAddCloseBtn.addEventListener("click", closeAddDialog);
  }
  if (agentAddOverlay) {
    agentAddOverlay.addEventListener("click", function (event) {
      if (event.target === agentAddOverlay) {
        closeAddDialog();
      }
    });
  }
  if (agentManualToggle) {
    agentManualToggle.addEventListener("click", function () {
      if (!agentManualForm) {
        return;
      }
      var willShow = agentManualForm.hidden;
      agentManualForm.hidden = !willShow;
      if (agentManualError) {
        agentManualError.textContent = "";
      }
      if (willShow) {
        initManualProviderSelect();
        loadProviderPresets().then(function () {
          if (agentManualForm && !agentManualForm.hidden) {
            initManualProviderSelect();
          }
        });
        if (agentManualName) {
          agentManualName.focus();
        }
      }
    });
  }
  if (agentManualProvider) {
    agentManualProvider.addEventListener("change", function () {
      if (agentManualModel) {
        agentManualModel.value = providerDefaultModel(agentManualProvider.value);
      }
    });
  }
  if (agentManualCancelBtn) {
    agentManualCancelBtn.addEventListener("click", function () {
      if (agentManualForm) {
        agentManualForm.hidden = true;
      }
      if (agentManualKey) {
        agentManualKey.value = "";
      }
      if (agentManualError) {
        agentManualError.textContent = "";
      }
    });
  }
  if (agentManualSaveBtn) {
    agentManualSaveBtn.addEventListener("click", saveManualAgent);
  }
  if (mcpNewBtn) {
    mcpNewBtn.addEventListener("click", function () {
      openMcpForm(null);
    });
  }
  if (mcpRefreshBtn) {
    mcpRefreshBtn.addEventListener("click", function () {
      loadMcpServers();
    });
  }
  if (mcpTransport) {
    mcpTransport.addEventListener("change", syncMcpTransportFields);
  }
  if (mcpSaveBtn) {
    mcpSaveBtn.addEventListener("click", saveMcpServer);
  }
  if (mcpCancelBtn) {
    mcpCancelBtn.addEventListener("click", closeMcpForm);
  }
  if (agentEditCloseBtn) {
    agentEditCloseBtn.addEventListener("click", closeEditDialog);
  }
  if (agentEditCancelBtn) {
    agentEditCancelBtn.addEventListener("click", closeEditDialog);
  }
  if (agentEditOverlay) {
    agentEditOverlay.addEventListener("click", function (event) {
      if (event.target === agentEditOverlay) {
        closeEditDialog();
      }
    });
  }
  if (agentEditProvider) {
    agentEditProvider.addEventListener("change", function () {
      if (agentEditModel) {
        agentEditModel.value = providerDefaultModel(agentEditProvider.value);
      }
    });
  }
  if (agentEditSaveBtn) {
    agentEditSaveBtn.addEventListener("click", saveEditAgent);
  }
  if (agentEditTestBtn) {
    agentEditTestBtn.addEventListener("click", testEditAgent);
  }
  if (agentEditDeleteBtn) {
    agentEditDeleteBtn.addEventListener("click", deleteEditAgent);
  }
  document.addEventListener("keydown", function (event) {
    if (event.key !== "Escape") {
      return;
    }
    if (agentEditOverlay && !agentEditOverlay.hidden) {
      closeEditDialog();
    } else if (agentAddOverlay && !agentAddOverlay.hidden) {
      closeAddDialog();
    }
  });

  // ---------- T16 说话档位 ----------

  function renderVoiceSetting() {
    if (!voiceLevelSelect) {
      return;
    }
    voiceLevelSelect.value = state.voice.level || "normal";
    voiceLevelSelect.disabled = !!state.voice.busy;
  }

  function loadVoiceSetting() {
    if (!voiceLevelSelect) {
      return Promise.resolve();
    }
    return api("/api/voice").then(function (data) {
      state.voice.level = (data && data.level) || "normal";
      state.voice.levels = (data && Array.isArray(data.levels)) ? data.levels : [];
      renderVoiceSetting();
    }, function () {
      renderVoiceSetting();
    });
  }

  function saveVoiceLevel(level) {
    if (state.voice.busy) {
      renderVoiceSetting();
      return;
    }
    state.voice.busy = true;
    renderVoiceSetting();
    apiJson("/api/voice", "POST", { level: level }).then(function (data) {
      state.voice.busy = false;
      state.voice.level = (data && data.level) || level;
      renderVoiceSetting();
      toast("说话档位已改为「" + (state.voice.level === "brief" ? "简明" :
        state.voice.level === "terse" ? "极简" :
        state.voice.level === "wenyan" ? "文言文" : "正常") + "」");
    }, function (err) {
      state.voice.busy = false;
      renderVoiceSetting();
      toast("保存说话档位失败：" + (err && err.message ? err.message : "网络错误"));
    });
  }

  if (voiceLevelSelect) {
    voiceLevelSelect.addEventListener("change", function () {
      saveVoiceLevel(voiceLevelSelect.value);
    });
  }

  function renderTaskCompress(task) {
    if (!taskCompress) {
      return;
    }
    if (!task) {
      taskCompress.hidden = true;
      return;
    }
    taskCompress.hidden = false;
    var stats = task.compress_stats || {};
    var count = Number(stats.count || 0);
    var orig = Number(stats.orig_chars || 0);
    var comp = Number(stats.comp_chars || 0);
    var pct = Number(stats.saved_percent || 0);
    if (taskCompressText) {
      taskCompressText.textContent = "省 token：原始 " + orig + " 字 → 压缩后 " + comp +
        " 字，省 " + pct + "%（共 " + count + " 次）" +
        (task.compress_global_enabled === false ? "（总开关已关）" : "");
    }
    if (taskRawBtn) {
      taskRawBtn.disabled = count <= 0;
    }
    if (taskCompressToggle) {
      taskCompressToggle.checked = !!task.compress_task_disabled;
    }
  }

  function toggleTaskCompress(task, disabled) {
    if (!task || !task.id) {
      return;
    }
    apiJson("/api/compress/setting", "POST", {
      task_id: task.id,
      enabled: !disabled
    }).then(function (data) {
      task.compress_task_disabled = !!disabled;
      task.compress_enabled = !!data.effective_enabled;
      task.compress_global_enabled = !!data.global_enabled;
      renderTaskCompress(task);
      toast(disabled ? "本任务已关闭压缩" : "本任务已恢复压缩");
    }, function (err) {
      if (taskCompressToggle) {
        taskCompressToggle.checked = !disabled;
      }
      toast("保存失败：" + (err && err.message ? err.message : "网络错误"));
    });
  }

  function rawItemMeta(item) {
    var parts = [];
    parts.push("类型：" + (item.kind || "auto"));
    parts.push("原始 " + Number(item.orig_chars || 0) + " 字 → 压缩后 " + Number(item.comp_chars || 0) + " 字");
    if (item.truncated) {
      parts.push("原文超过 2MB 已截断");
    }
    if (item.created_at) {
      parts.push(formatTime(item.created_at));
    }
    return parts.join(" · ");
  }

  function renderRawViewer() {
    if (!rawModal) {
      return;
    }
    var r = state.raw;
    if (!r.items.length) {
      rawPos.textContent = "";
      rawPrevBtn.disabled = true;
      rawNextBtn.disabled = true;
      return;
    }
    rawPos.textContent = "第 " + (r.index + 1) + " / " + r.items.length + " 条（最新在前）";
    rawPrevBtn.disabled = r.index <= 0;
    rawNextBtn.disabled = r.index >= r.items.length - 1;
  }

  function loadRawItemAt(index) {
    var r = state.raw;
    if (index < 0 || index >= r.items.length) {
      return Promise.resolve();
    }
    r.index = index;
    renderRawViewer();
    var meta = r.items[index];
    return api("/api/compress/item?id=" + encodeURIComponent(meta.id)).then(function (data) {
      if (state.raw.index !== index) {
        return;
      }
      var item = data && data.item ? data.item : data;
      rawMeta.textContent = rawItemMeta(item);
      rawText.textContent = item.original || "";
    }, function (err) {
      rawMeta.textContent = "读取原文失败：" + (err && err.message ? err.message : "网络错误");
      rawText.textContent = "";
    });
  }

  function openRawViewer(taskId) {
    if (!rawModal || !taskId) {
      return;
    }
    state.raw.loading = true;
    api("/api/compress/items?task_id=" + encodeURIComponent(taskId) + "&limit=200").then(function (data) {
      state.raw.loading = false;
      state.raw.items = Array.isArray(data.items) ? data.items : [];
      state.raw.index = 0;
      rawModal.hidden = false;
      if (!state.raw.items.length) {
        rawMeta.textContent = "这个任务还没有压过的原文";
        rawText.textContent = "";
        renderRawViewer();
        return;
      }
      renderRawViewer();
      loadRawItemAt(0);
    }, function (err) {
      state.raw.loading = false;
      toast("加载原文列表失败：" + (err && err.message ? err.message : "网络错误"));
    });
  }

  function closeRawViewer() {
    if (!rawModal) {
      return;
    }
    rawModal.hidden = true;
    rawText.textContent = "";
  }

  // T44：任务总览就地展开 / 标注 / 删除
  var TASK_NOTE_MAX_LEN = 40;

  function findOverviewTask(tid) {
    var tasks = state.overviewTasks || [];
    for (var i = 0; i < tasks.length; i += 1) {
      if (tasks[i] && tasks[i].id === tid) {
        return tasks[i];
      }
    }
    return null;
  }

  function taskDeleteBlocked(status) {
    return status === "queued" || status === "running" || status === "waiting_confirm";
  }

  function truncateTaskNote(value) {
    var text = String(value == null ? "" : value);
    if (text.length <= TASK_NOTE_MAX_LEN) {
      return { value: text, truncated: false };
    }
    return { value: text.slice(0, TASK_NOTE_MAX_LEN), truncated: true };
  }

  function loadTaskDetail(tid, force) {
    if (!tid) {
      return;
    }
    if (state.taskDetailLoading[tid]) {
      return;
    }
    if (!force && state.taskDetailCache[tid]) {
      return;
    }
    if (force) {
      delete state.taskDetailCache[tid];
    }
    state.taskDetailLoading[tid] = true;
    api("/api/tasks/" + encodeURIComponent(tid)).then(function (data) {
      state.taskDetailLoading[tid] = false;
      if (!data || !data.task || !data.task.id) {
        state.taskDetailError[tid] = "任务不存在";
      } else {
        state.taskDetailCache[tid] = data;
        delete state.taskDetailError[tid];
      }
      if (state.expandedTaskIds[tid]) {
        renderTaskOverview();
      }
    }, function (err) {
      state.taskDetailLoading[tid] = false;
      state.taskDetailError[tid] = err && err.message ? err.message : "网络错误";
      if (state.expandedTaskIds[tid]) {
        renderTaskOverview();
      }
    });
  }

  function syncExpandedTaskDetails() {
    var byId = {};
    (state.overviewTasks || []).forEach(function (task) {
      if (task && task.id) {
        byId[task.id] = task;
      }
    });
    Object.keys(state.expandedTaskIds || {}).forEach(function (tid) {
      var overview = byId[tid];
      if (!overview) {
        // 任务已经不在总览里了，清掉展开状态和缓存
        delete state.expandedTaskIds[tid];
        delete state.taskDetailCache[tid];
        delete state.taskDetailError[tid];
        return;
      }
      var cached = state.taskDetailCache[tid];
      if (!cached || !cached.task) {
        return;
      }
      if (overview.status && cached.task.status !== overview.status) {
        // 状态变了（比如跑完 / 失败）——重拉一次拿到最终回答
        delete state.taskDetailCache[tid];
        delete state.taskDetailError[tid];
      } else if (typeof overview.note === "string") {
        cached.task.note = overview.note;
      }
    });
    Object.keys(state.expandedTaskIds || {}).forEach(function (tid) {
      if (!state.taskDetailCache[tid] && !state.taskDetailLoading[tid] && !state.taskDetailError[tid]) {
        loadTaskDetail(tid);
      }
    });
  }

  function toggleOverviewTask(tid) {
    if (!tid) {
      return;
    }
    if (state.expandedTaskIds[tid]) {
      delete state.expandedTaskIds[tid];
      renderTaskOverview();
      return;
    }
    state.expandedTaskIds[tid] = true;
    delete state.taskDetailError[tid];
    renderTaskOverview();
    if (!state.taskDetailCache[tid]) {
      loadTaskDetail(tid);
    }
  }

  function detailKV(label, value) {
    var item = makeEl("div", "task-overview-detail-kv");
    item.appendChild(makeEl("span", "task-overview-detail-k", label));
    item.appendChild(makeEl("span", "task-overview-detail-v", value));
    return item;
  }

  function renderTaskOverviewDetail(task) {
    var detail = makeEl("div", "task-overview-detail");
    var cached = state.taskDetailCache[task.id];
    if (!cached || !cached.task) {
      if (state.taskDetailError[task.id]) {
        detail.appendChild(makeEl(
          "div",
          "task-overview-detail-error",
          "加载任务详情失败：" + state.taskDetailError[task.id]
        ));
      } else {
        detail.appendChild(makeEl("div", "task-overview-detail-loading", "正在加载任务详情…"));
      }
      return detail;
    }
    var t = cached.task;
    var status = t.status || "";
    var grid = makeEl("div", "task-overview-detail-grid");
    grid.appendChild(detailKV("状态", t.status_label || taskStatusText(status)));
    grid.appendChild(detailKV("开始时间", formatFullTime(t.started_at || t.created_at) || "—"));
    grid.appendChild(detailKV("用时", formatElapsed(taskElapsedFor(t))));
    var tokenTotal = typeof t.tokens_total === "number"
      ? t.tokens_total
      : ((t.tokens_in || 0) + (t.tokens_out || 0));
    grid.appendChild(detailKV("Token", String(tokenTotal)));
    var agentName = t.cli || (t.meta && t.meta.agent_name) || t.agent_id || "—";
    grid.appendChild(detailKV("智能体", agentName));
    grid.appendChild(detailKV("会话名", t.session_title || t.session_name || "无会话"));
    grid.appendChild(detailKV("工作区目录", t.workdir || t.base_dir || "—"));
    detail.appendChild(grid);

    detail.appendChild(makeEl("div", "task-overview-detail-label", "任务内容"));
    detail.appendChild(makeEl(
      "div",
      "task-overview-detail-text",
      String(t.prompt || "").trim() || "（无内容）"
    ));

    detail.appendChild(makeEl("div", "task-overview-detail-label", "结果"));
    var answer = String(t.final_answer || "").trim();
    var resultText = "";
    var isError = false;
    var reason = String(t.error || "").trim();
    if (answer) {
      resultText = answer;
    } else if (status === "failed" || status === "timeout" || status === "cancelled" || status === "interrupted") {
      isError = true;
      var lines = [];
      if (status === "failed") {
        lines.push("原因：" + (reason || "任务失败"));
        lines.push("下一步：可以点「重试」重新执行，或检查工作区后重新发送。");
      } else if (status === "timeout") {
        lines.push("原因：" + (reason || "任务超时"));
        lines.push("下一步：可以点「重试」，或把任务拆小一点再试。");
      } else if (status === "cancelled") {
        lines.push("原因：" + (reason || "任务已停止"));
        lines.push("下一步：需要的话点「重试」重新执行。");
      } else {
        lines.push("原因：" + (reason || "任务已中断"));
        lines.push("下一步：可以点「重试」重新执行。");
      }
      resultText = lines.join("\n");
    } else if (status === "queued" || status === "running" || status === "needs_input" || status === "waiting_confirm") {
      resultText = "任务还没结束，完成后这里会显示结果。";
    } else {
      resultText = "任务已完成，但没有返回文字结果。";
    }
    var resultBox = makeEl(
      "div",
      "task-overview-detail-text" + (isError ? " is-error" : ""),
      resultText
    );
    detail.appendChild(resultBox);
    return detail;
  }

  function renderTaskNoteForm(task) {
    var form = makeEl("div", "task-overview-note-form");
    var input = makeEl("input", "task-overview-note-input");
    input.type = "text";
    input.value = state.noteEditing && state.noteEditing.tid === task.id
      ? String(state.noteEditing.value == null ? "" : state.noteEditing.value)
      : "";
    input.placeholder = "写个标注（最多 40 字），留空保存可清空";
    input.setAttribute("aria-label", "任务标注");
    form.appendChild(input);
    var saveBtn = makeEl("button", "task-overview-btn", "保存");
    saveBtn.type = "button";
    saveBtn.dataset.action = "note-save";
    form.appendChild(saveBtn);
    var cancelBtn = makeEl("button", "task-overview-btn", "取消");
    cancelBtn.type = "button";
    cancelBtn.dataset.action = "note-cancel";
    form.appendChild(cancelBtn);
    return form;
  }

  function focusNoteInput(tid, selStart, selEnd) {
    var items = taskOverviewList.querySelectorAll(".task-overview-item");
    for (var i = 0; i < items.length; i += 1) {
      if (items[i].dataset.id !== tid) {
        continue;
      }
      var input = items[i].querySelector(".task-overview-note-input");
      if (!input) {
        return;
      }
      input.focus();
      if (typeof selStart === "number") {
        try {
          input.setSelectionRange(selStart, typeof selEnd === "number" ? selEnd : selStart);
        } catch (e) {
          /* 某些输入类型不支持 setSelectionRange，忽略 */
        }
      }
      return;
    }
  }

  function startNoteEdit(tid) {
    var task = findOverviewTask(tid);
    if (!task) {
      return;
    }
    if (state.noteEditing && state.noteEditing.tid === tid) {
      state.noteEditing = null;
      renderTaskOverview();
      return;
    }
    state.noteEditing = {
      tid: tid,
      value: task.note ? String(task.note) : ""
    };
    renderTaskOverview();
    focusNoteInput(tid, state.noteEditing.value.length, state.noteEditing.value.length);
  }

  function cancelNoteEdit() {
    state.noteEditing = null;
    renderTaskOverview();
  }

  function saveTaskNote(tid) {
    if (!tid) {
      return;
    }
    var value = "";
    if (state.noteEditing && state.noteEditing.tid === tid) {
      value = String(state.noteEditing.value == null ? "" : state.noteEditing.value);
    } else {
      var current = findOverviewTask(tid);
      value = current && current.note ? String(current.note) : "";
    }
    var cut = truncateTaskNote(value.trim());
    var note = cut.value.trim();
    apiJson("/api/tasks/" + encodeURIComponent(tid) + "/note", "POST", { note: note })
      .then(function (data) {
        var saved = data && typeof data.note === "string" ? data.note : note;
        var task = findOverviewTask(tid);
        if (task) {
          task.note = saved;
        }
        var cached = state.taskDetailCache[tid];
        if (cached && cached.task) {
          cached.task.note = saved;
        }
        if (state.task && state.task.id === tid) {
          state.task.note = saved;
        }
        state.noteEditing = null;
        renderTaskOverview();
        if (cut.truncated) {
          toast(saved ? "标注已保存（超过 40 字已截断）" : "标注已清空");
        } else {
          toast(saved ? "标注已保存" : "标注已清空");
        }
      }, function (err) {
        toast("保存标注失败：" + (err && err.message ? err.message : "网络错误"));
      });
  }

  function openTaskDeleteConfirm(tid) {
    var task = findOverviewTask(tid);
    if (!task) {
      return;
    }
    if (taskDeleteBlocked(task.status)) {
      toast("任务还在跑，先停掉再删");
      return;
    }
    state.pendingDeleteTaskId = tid;
    if (taskDeleteConfirmOkBtn) {
      taskDeleteConfirmOkBtn.disabled = false;
    }
    if (taskDeleteConfirmCancelBtn) {
      taskDeleteConfirmCancelBtn.disabled = false;
    }
    if (taskDeleteConfirmModal) {
      taskDeleteConfirmModal.hidden = false;
    }
  }

  function hideTaskDeleteConfirm() {
    if (taskDeleteConfirmModal) {
      taskDeleteConfirmModal.hidden = true;
    }
    state.pendingDeleteTaskId = null;
  }

  function removeTaskFromOverviewLocal(tid) {
    state.overviewTasks = (state.overviewTasks || []).filter(function (task) {
      return task && task.id !== tid;
    });
    delete state.expandedTaskIds[tid];
    delete state.taskDetailCache[tid];
    delete state.taskDetailLoading[tid];
    delete state.taskDetailError[tid];
    if (state.noteEditing && state.noteEditing.tid === tid) {
      state.noteEditing = null;
    }
    // 下方「当前任务」正显示这条任务的话一起清空
    if (state.task && state.task.id === tid) {
      state.task = null;
      state.steps = [];
      state.expandedSteps = {};
      renderTask();
    }
    if (state.taskPinnedId === tid) {
      state.taskPinnedId = null;
    }
    if (state.reviewTaskId === tid) {
      state.review = null;
      state.reviewTaskId = null;
      renderReview();
    }
    if (state.groupWork && state.groupWork[tid]) {
      delete state.groupWork[tid];
    }
    renderTaskOverview();
  }

  function confirmTaskDelete() {
    var tid = state.pendingDeleteTaskId;
    if (!tid) {
      return;
    }
    if (taskDeleteConfirmOkBtn) {
      taskDeleteConfirmOkBtn.disabled = true;
    }
    if (taskDeleteConfirmCancelBtn) {
      taskDeleteConfirmCancelBtn.disabled = true;
    }
    // 只删数据库里的任务记录，不动工作区目录和用户文件
    api("/api/tasks/" + encodeURIComponent(tid), { method: "DELETE" }).then(function () {
      hideTaskDeleteConfirm();
      removeTaskFromOverviewLocal(tid);
      toast("已删除任务记录（工作区文件未动）");
    }, function (err) {
      hideTaskDeleteConfirm();
      toast("删除失败：" + (err && err.message ? err.message : "网络错误"));
      loadTaskOverview();
    });
  }

  function renderTaskOverview() {
    // 轮询重绘前记住正在编辑的标注输入框和光标位置，重绘后恢复焦点
    var activeNoteTid = "";
    var selStart = null;
    var selEnd = null;
    if (
      document.activeElement &&
      document.activeElement.classList &&
      document.activeElement.classList.contains("task-overview-note-input")
    ) {
      var focusedItem = document.activeElement.closest(".task-overview-item");
      if (focusedItem) {
        activeNoteTid = focusedItem.dataset.id || "";
        if (typeof document.activeElement.selectionStart === "number") {
          selStart = document.activeElement.selectionStart;
          selEnd = document.activeElement.selectionEnd;
        }
      }
    }
    taskOverviewList.textContent = "";
    var tasks = state.overviewTasks || [];
    taskOverviewCount.textContent = String(tasks.length);
    if (!tasks.length) {
      taskOverviewList.appendChild(makeEl("li", "empty-state", "暂无任务"));
      return;
    }
    tasks.forEach(function (task) {
      var li = makeEl("li", "task-overview-item");
      li.dataset.id = task.id;
      var expanded = !!state.expandedTaskIds[task.id];
      if (expanded) {
        li.classList.add("is-expanded");
      }
      if (state.task && state.task.id === task.id) {
        li.classList.add("is-selected");
      }
      var main = makeEl("button", "task-overview-main");
      main.type = "button";
      main.dataset.action = "toggle";
      main.setAttribute("aria-expanded", expanded ? "true" : "false");
      main.title = expanded ? "点击折叠任务详情" : "点击展开任务详情";

      var line = makeEl("div", "task-overview-line");
      var dot = makeEl("span", "task-dot " + taskDotClass(task.status));
      dot.setAttribute("aria-hidden", "true");
      line.appendChild(dot);
      line.appendChild(makeEl(
        "span",
        "task-overview-title",
        task.title || task.prompt || "未命名任务"
      ));
      line.appendChild(makeEl(
        "span",
        "task-overview-status",
        task.status_label || taskStatusText(task.status)
      ));
      main.appendChild(line);

      var meta = makeEl("div", "task-overview-meta");
      meta.appendChild(makeEl("span", "", "会话：" + (task.session_title || "无会话")));
      meta.appendChild(makeEl("span", "", "用时 " + formatElapsed(taskElapsedFor(task))));
      var tokenTotal = typeof task.tokens_total === "number"
        ? task.tokens_total
        : ((task.tokens_in || 0) + (task.tokens_out || 0));
      meta.appendChild(makeEl("span", "", "Token " + tokenTotal));
      main.appendChild(meta);
      li.appendChild(main);

      if (task.note) {
        li.appendChild(makeEl("div", "task-overview-note", "标注：" + task.note));
      }
      if (task.conflict_text) {
        li.appendChild(makeEl("div", "task-conflict", task.conflict_text));
      }

      // 卡片按钮：标注 / 改标注、删除
      var active = taskDeleteBlocked(task.status);
      var actions = makeEl("div", "task-overview-actions");
      var noteBtn = makeEl("button", "task-overview-btn", task.note ? "改标注" : "标注");
      noteBtn.type = "button";
      noteBtn.dataset.action = "note";
      noteBtn.title = task.note ? "修改或清空这条任务的标注" : "给这条任务加标注";
      actions.appendChild(noteBtn);

      var deleteBtn = makeEl("button", "task-overview-btn task-overview-delete-btn", "删除");
      deleteBtn.type = "button";
      deleteBtn.dataset.action = "delete";
      if (active) {
        deleteBtn.disabled = true;
        deleteBtn.title = "任务还在跑，先停掉再删";
      } else {
        deleteBtn.title = "删除这条任务记录（只删工作台的记录，不动工作区里的文件）";
      }
      actions.appendChild(deleteBtn);
      if (active) {
        actions.appendChild(makeEl("span", "task-overview-delete-hint", "任务还在跑，先停掉再删"));
      }
      li.appendChild(actions);

      if (state.noteEditing && state.noteEditing.tid === task.id) {
        li.appendChild(renderTaskNoteForm(task));
      }
      if (expanded) {
        li.appendChild(renderTaskOverviewDetail(task));
      }

      if (task.status === "queued") {
        li.classList.add("has-cancel");
        var cancelBtn = makeEl("button", "task-cancel-btn", "取消");
        cancelBtn.type = "button";
        cancelBtn.dataset.action = "cancel";
        cancelBtn.title = "取消排队中的任务";
        li.appendChild(cancelBtn);
      }
      taskOverviewList.appendChild(li);
    });
    if (activeNoteTid) {
      focusNoteInput(activeNoteTid, selStart, selEnd);
    }
  }

  function renderAll() {
    renderSessions();
    renderChat();
    renderPending();
    renderTask();
    renderTaskOverview();
  }

  // ---------- T47 回复语音播报 ----------

  function speechMessageId(msg) {
    if (!msg || msg.id === undefined || msg.id === null) {
      return "";
    }
    return String(msg.id);
  }

  function speechMessageText(msg) {
    return msg && typeof msg.content === "string" ? msg.content : "";
  }

  function updateSpeechButtons() {
    if (!messageFeed) {
      return;
    }
    var buttons = messageFeed.querySelectorAll(".msg-speak-btn");
    for (var i = 0; i < buttons.length; i += 1) {
      var btn = buttons[i];
      var id = btn.dataset.msgId || "";
      var playing = !!state.speak.playingId && state.speak.playingId === id;
      btn.textContent = playing ? "⏹ 停" : "🔊 念";
      btn.classList.toggle("is-playing", playing);
      btn.setAttribute("aria-pressed", playing ? "true" : "false");
      btn.title = playing ? "停止播报这条回复" : "把这条回复念出来";
    }
  }

  function stopSpeakRequest(silent) {
    var had = !!state.speak.playingId;
    state.speak.playingId = "";
    state.speak.playingText = "";
    updateSpeechButtons();
    if (!had) {
      return Promise.resolve(true);
    }
    return apiJson("/api/speech/stop", "POST", {}).then(function () {
      return true;
    }, function (err) {
      if (!silent) {
        toast("停止播报失败：" + (err && err.message ? err.message : "网络错误"));
      }
      return false;
    });
  }

  function playSpeechMessage(msg, opts) {
    var isAuto = !!(opts && opts.auto);
    var text = speechMessageText(msg);
    if (!msg || !text.trim()) {
      if (!isAuto) {
        toast("这条回复没有可播报的内容");
      }
      return Promise.resolve(false);
    }
    if (state.speak.busy) {
      return Promise.resolve(false);
    }
    var id = speechMessageId(msg);
    var prevId = state.speak.playingId;
    var prevText = state.speak.playingText;
    state.speak.busy = true;
    return apiJson("/api/speech/play", "POST", {
      text: text,
      message_id: id
    }).then(function (data) {
      state.speak.busy = false;
      state.speak.playingId = id;
      state.speak.playingText = text;
      state.speak.lastPollAt = Date.now();
      updateSpeechButtons();
      if (data && data.message && data.truncated && !isAuto) {
        toast(data.message);
      }
      return true;
    }, function (err) {
      state.speak.busy = false;
      // 请求失败时服务端没停旧播报，恢复原按钮状态
      state.speak.playingId = prevId || "";
      state.speak.playingText = prevText || "";
      updateSpeechButtons();
      toast((isAuto ? "自动播报失败：" : "播报失败：") +
        (err && err.message ? err.message : "网络错误"));
      return false;
    });
  }

  function toggleSpeechMessage(msg) {
    if (!msg) {
      return;
    }
    var id = speechMessageId(msg);
    if (state.speak.playingId && state.speak.playingId === id) {
      stopSpeakRequest(false);
      return;
    }
    playSpeechMessage(msg, {});
  }

  function speechPollTick() {
    if (!state.speak.playingId || state.speak.busy) {
      return;
    }
    if (Date.now() - state.speak.lastPollAt < 600) {
      return;
    }
    state.speak.lastPollAt = Date.now();
    var polledId = state.speak.playingId;
    api("/api/speech/status").then(function (data) {
      if (state.speak.playingId !== polledId) {
        return;
      }
      if (!data || !data.playing) {
        state.speak.playingId = "";
        state.speak.playingText = "";
        updateSpeechButtons();
      }
    }, function () {});
  }

  function speechIsAssistantReply(msg) {
    if (!msg || msg.role !== "assistant") {
      return false;
    }
    var meta = msg.meta && typeof msg.meta === "object" ? msg.meta : {};
    if (meta.coordinator || meta.pending === true) {
      return false;
    }
    return typeof msg.content === "string" && msg.content.trim() !== "";
  }

  function findAutoSpeakReply(prevMessages, nextMessages) {
    var prevById = {};
    (prevMessages || []).forEach(function (msg) {
      prevById[speechMessageId(msg)] = msg;
    });
    var chosen = null;
    (nextMessages || []).forEach(function (msg) {
      if (!speechIsAssistantReply(msg)) {
        return;
      }
      var id = speechMessageId(msg);
      if (!id) {
        return;
      }
      var prev = prevById[id];
      var prevContent = prev ? speechMessageText(prev) : null;
      var prevMeta = prev && prev.meta && typeof prev.meta === "object" ? prev.meta : {};
      var changed = !prev || prevContent !== speechMessageText(msg) ||
        (prevMeta.pending === true && !(msg.meta && msg.meta.pending === true));
      if (changed) {
        chosen = msg;
      }
    });
    return chosen;
  }

  function handleMessagesSpeech(prevMessages, nextMessages, isInitial) {
    if (isInitial) {
      // 切会话或首次加载：停掉旧朗读，但不自动念历史回复
      stopSpeakRequest(true);
      return;
    }
    var playingId = state.speak.playingId;
    if (playingId) {
      var oldMsg = null;
      (prevMessages || []).forEach(function (msg) {
        if (speechMessageId(msg) === playingId) {
          oldMsg = msg;
        }
      });
      var newMsg = null;
      (nextMessages || []).forEach(function (msg) {
        if (speechMessageId(msg) === playingId) {
          newMsg = msg;
        }
      });
      var oldText = oldMsg ? speechMessageText(oldMsg) : "";
      var newText = newMsg ? speechMessageText(newMsg) : "";
      // 正在念的回复被改过、重生成或删掉了：停止旧的朗读
      if (!newMsg || oldText !== newText) {
        stopSpeakRequest(true);
      }
    }
    if (!state.speak.auto) {
      return;
    }
    var reply = findAutoSpeakReply(prevMessages, nextMessages);
    if (reply) {
      playSpeechMessage(reply, { auto: true });
    }
  }

  function readAutoSpeakPref() {
    try {
      return window.localStorage.getItem(AUTO_SPEAK_STORAGE_KEY) === "1";
    } catch (e) {
      return false;
    }
  }

  function saveAutoSpeakPref(enabled) {
    try {
      window.localStorage.setItem(AUTO_SPEAK_STORAGE_KEY, enabled ? "1" : "0");
    } catch (e) {
      /* 隐私模式下 localStorage 不可用，忽略即可 */
    }
  }

  function renderAutoSpeakSetting() {
    var enabled = !!state.speak.auto;
    if (autoSpeakEnabled) {
      autoSpeakEnabled.checked = enabled;
    }
    if (speechStateEl) {
      speechStateEl.textContent = enabled ? "已开启" : "已关闭";
      speechStateEl.classList.toggle("is-on", enabled);
    }
  }

  function initAutoSpeakSetting() {
    state.speak.auto = readAutoSpeakPref();
    renderAutoSpeakSetting();
  }

  function saveAutoSpeakSetting(enabled) {
    state.speak.auto = !!enabled;
    saveAutoSpeakPref(state.speak.auto);
    renderAutoSpeakSetting();
    toast(state.speak.auto ? "已开启自动播报回复" : "已关闭自动播报回复");
  }

  // ---------- 数据加载与操作 ----------

  function loadSessions() {
    return api("/api/sessions").then(function (data) {
      state.sessions = Array.isArray(data.sessions) ? data.sessions : [];
      state.activeId = pickActiveId();
      saveActiveId(state.activeId);
      renderSessions();
      return state.activeId;
    });
  }

  function loadMessages(id) {
    if (!id) {
      state.messages = [];
      state.messagesSig = "";
      state.messagesSessionId = "";
      renderChat();
      return Promise.resolve();
    }
    return api("/api/sessions/" + encodeURIComponent(id) + "/messages").then(function (data) {
      if (state.activeId !== id) {
        return;
      }
      loadSessionStats(id);
      if (data.session) {
        updateSessionLocal(data.session);
      }
      var nextMessages = Array.isArray(data.messages) ? data.messages : [];
      var sig = JSON.stringify(nextMessages);
      if (sig === state.messagesSig) {
        // 轮询回来内容没变就不重绘，避免整页抖动
        return;
      }
      var prevMessages = state.messages.slice();
      var isInitial = state.messagesSessionId !== id;
      state.messages = nextMessages;
      state.messagesSig = sig;
      state.messagesSessionId = id;
      reconcileGroupWork(state.messages, id);
      handleMessagesSpeech(prevMessages, nextMessages, isInitial);
      renderSessions();
      renderChat();
    });
  }

  // ---------- T33 群聊：任务步骤轮询与工作过程 ----------

  function registerGroupSendTasks(sid, data) {
    var tasks = data && Array.isArray(data.tasks) ? data.tasks : [];
    tasks.forEach(function (item) {
      if (!item || !item.task_id) {
        return;
      }
      var agent = item.agent_id ? findAgent(item.agent_id) : null;
      var entry = ensureGroupWork(item.task_id, {
        sessionId: sid,
        agentId: item.agent_id || "",
        agentName: agent ? (agent.name || "") : "",
        status: "running",
        active: true,
        lastAt: 0,
        startedAt: Date.now()
      });
      if (!entry.touched) {
        entry.expanded = true;
      }
      // 立刻显示「正在干活」，随后轮询每一步
      refreshGroupWork(item.task_id);
    });
    renderGroupMemberBar();
  }

  function refreshGroupWork(tid) {
    var entry = state.groupWork[tid];
    if (!entry || entry.loading) {
      return Promise.resolve();
    }
    entry.loading = true;
    entry.lastAt = Date.now();
    var wasActive = !!entry.active;
    return api("/api/tasks/" + encodeURIComponent(tid)).then(function (data) {
      entry.loading = false;
      var task = data && data.task ? data.task : {};
      var meta = task.meta && typeof task.meta === "object" ? task.meta : {};
      entry.task = task;
      if (task.status) {
        entry.status = task.status;
      }
      entry.steps = Array.isArray(data && data.steps) ? data.steps : [];
      entry.diff = data && data.diff && typeof data.diff === "object" ? data.diff : {};
      if (!entry.diffFilesOpen || typeof entry.diffFilesOpen !== "object") {
        entry.diffFilesOpen = {};
      }
      entry.loaded = true;
      var nextSig = JSON.stringify({
        status: entry.status,
        steps: entry.steps,
        files: (entry.diff && Array.isArray(entry.diff.files)) ? entry.diff.files : [],
        tokens: [task.tokens_in, task.tokens_out, task.cached_tokens, task.duration_ms]
      });
      var stateChanged = entry.sig !== nextSig;
      entry.sig = nextSig;
      if (task.agent_id && !entry.agentId) {
        entry.agentId = task.agent_id;
      }
      var agent = entry.agentId ? findAgent(entry.agentId) : null;
      if (agent && agent.name) {
        entry.agentName = agent.name;
      } else if (meta.agent_name && !entry.agentName) {
        entry.agentName = meta.agent_name;
      }
      if (task.error && !entry.error) {
        entry.error = String(task.error);
      }
      if (!isTaskActive(entry.status)) {
        entry.active = false;
        var sid = entry.sessionId;
        if (sid && wasActive) {
          loadSessions().catch(function () {});
          loadTaskOverview();
          loadSessionStats(sid);
          if (state.activeId === sid) {
            loadMessages(sid).catch(function () {});
          }
        }
      }
      if (state.activeId === entry.sessionId && stateChanged) {
        renderChat();
      }
      renderGroupMemberBar();
      return data;
    }, function () {
      entry.loading = false;
    });
  }

  function pollGroupWorkTick() {
    var now = Date.now();
    Object.keys(state.groupWork).forEach(function (tid) {
      var work = state.groupWork[tid];
      if (!work || !work.active || work.loading) {
        return;
      }
      if (now - (work.lastAt || 0) < 700) {
        return;
      }
      refreshGroupWork(tid);
    });
  }

  function toggleGroupWork(tid) {
    var work = state.groupWork[tid];
    if (!work) {
      return;
    }
    work.expanded = !work.expanded;
    work.touched = true;
    if (work.expanded && !work.loaded) {
      refreshGroupWork(tid);
    }
    renderChat();
  }

  function loadGroupSessionTasks(sid) {
    return api("/api/sessions/" + encodeURIComponent(sid) + "/tasks").then(function (data) {
      if (state.activeId !== sid) {
        return;
      }
      var tasks = Array.isArray(data.tasks) ? data.tasks : [];
      tasks.forEach(function (task) {
        if (!task || !task.id) {
          return;
        }
        var meta = task.meta && typeof task.meta === "object" ? task.meta : {};
        var entry = ensureGroupWork(task.id, null);
        entry.sessionId = sid;
        if (task.agent_id) {
          entry.agentId = task.agent_id;
        }
        var agent = entry.agentId ? findAgent(entry.agentId) : null;
        entry.agentName = (agent && agent.name) || meta.agent_name || entry.agentName;
        entry.status = task.status || entry.status;
        if (task.created_at) {
          entry.startedAt = task.created_at;
        }
        entry.active = isTaskActive(entry.status);
        if (entry.active && !entry.touched) {
          entry.expanded = true;
        }
      });
      tasks.forEach(function (task) {
        var work = task && task.id ? state.groupWork[task.id] : null;
        if (work && work.sessionId === sid && work.active) {
          refreshGroupWork(work.taskId);
        }
      });
      renderChat();
      renderGroupMemberBar();
    }).catch(function () {
      /* 任务列表加载失败不影响群聊窗口 */
    });
  }

  function loadTaskOverview() {
    if (overviewBusy) {
      return Promise.resolve();
    }
    overviewBusy = true;
    state.lastOverviewAt = Date.now();
    return api("/api/tasks").then(function (data) {
      overviewBusy = false;
      state.overviewTasks = Array.isArray(data.tasks) ? data.tasks : [];
      syncExpandedTaskDetails();
      renderTaskOverview();
      checkDangerFromOverview();
    }, function () {
      overviewBusy = false;
    });
  }

  function refreshTask(tid) {
    if (!tid || taskPollBusy) {
      return Promise.resolve();
    }
    taskPollBusy = true;
    return api("/api/tasks/" + encodeURIComponent(tid)).then(function (data) {
      taskPollBusy = false;
      if (!data || !data.task) {
        return;
      }
      // 防止切会话后旧任务的结果盖到当前会话面板；从总览点开的任务允许跨会话查看
      var pinned = state.taskPinnedId === data.task.id;
      if (state.activeId && data.task.session_id && data.task.session_id !== state.activeId && !pinned) {
        return;
      }
      var prev = state.task;
      var wasActive = !!(prev && prev.id === data.task.id && isTaskActive(prev.status));
      state.task = data.task;
      state.steps = Array.isArray(data.steps) ? data.steps : [];
      state.expandedSteps = state.expandedSteps || {};
      renderTask();
      renderTaskOverview();
      if (wasActive && !isTaskActive(data.task.status)) {
        // 任务刚结束：刷新聊天记录、总览和改动
        loadTaskOverview();
        loadReview(data.task.id);
        if (state.activeId) {
          loadMessages(state.activeId).catch(function () {});
          loadSessions().catch(function () {});
        }
      }
    }, function () {
      taskPollBusy = false;
    });
  }

  function openOverviewTask(tid) {
    var found = null;
    for (var i = 0; i < state.overviewTasks.length; i += 1) {
      if (state.overviewTasks[i].id === tid) {
        found = state.overviewTasks[i];
        break;
      }
    }
    if (!found) {
      return;
    }
    state.taskPinnedId = tid;
    state.task = found;
    state.steps = [];
    state.expandedSteps = {};
    renderTask();
    renderTaskOverview();
    api("/api/tasks/" + encodeURIComponent(tid)).then(function (data) {
      if (state.taskPinnedId !== tid || !data || !data.task) {
        return;
      }
      state.task = data.task;
      state.steps = Array.isArray(data.steps) ? data.steps : [];
      renderTask();
      renderTaskOverview();
    }).catch(function (err) {
      toast("加载任务步骤失败：" + (err && err.message ? err.message : "网络错误"));
    });
  }

  function cancelQueuedTask(tid) {
    apiJson("/api/tasks/" + encodeURIComponent(tid) + "/stop", "POST", {})
      .then(function (data) {
        toast("已取消排队任务");
        if (state.task && state.task.id === tid && data.task) {
          state.task = data.task;
          renderTask();
        }
        loadTaskOverview();
      })
      .catch(function (err) {
        toast("取消失败：" + (err && err.message ? err.message : "网络错误"));
      });
  }

  function loadSessionTasks(sid) {
    state.taskPinnedId = null;
    if (!sid) {
      state.task = null;
      state.steps = [];
      renderTask();
      return Promise.resolve();
    }
    var session = findSession(sid);
    if (session && session.kind === "group") {
      state.task = null;
      state.steps = [];
      renderTask();
      return loadGroupSessionTasks(sid);
    }
    return api("/api/sessions/" + encodeURIComponent(sid) + "/tasks").then(function (data) {
      if (state.activeId !== sid) {
        return;
      }
      var tasks = Array.isArray(data.tasks) ? data.tasks : [];
      if (!tasks.length) {
        state.task = null;
        state.steps = [];
        renderTask();
        return;
      }
      state.task = tasks[0];
      state.steps = [];
      state.expandedSteps = {};
      renderTask();
      return refreshTask(tasks[0].id);
    }).catch(function () {
      /* 任务列表加载失败不影响聊天 */
    });
  }

  function pollTick() {
    if (document.hidden) {
      return;
    }
    if (state.task) {
      taskElapsed.textContent = "用时 " + formatElapsed(taskElapsedMs());
      if (isTaskActive(state.task.status)) {
        refreshTask(state.task.id);
      }
    }
    if (!overviewBusy && Date.now() - state.lastOverviewAt >= 1500) {
      loadTaskOverview();
    }
    // 手机回的话会写进当前会话，这里定时刷新聊天窗口让它自动出现
    if (state.view === "chat" && state.activeId && !state.sending &&
        Date.now() - state.lastMessagesPollAt >= 2000) {
      state.lastMessagesPollAt = Date.now();
      loadMessages(state.activeId).catch(function () {});
    }
    // T31：智能体状态每约 3 秒刷新一次（只更新文字/类名，不重建正在编辑的输入）
    if (!state.agents.busy && Date.now() - state.agents.lastAt >= 3000) {
      loadAgents();
    }
    // T33：群聊里正在跑的成员任务轮询步骤，直到各自完成
    pollGroupWorkTick();
    if (state.view === "settings" || state.view === "mobile") {
      updateMobileCountdown();
      if (Date.now() - state.lastMobilePollAt >= 3000) {
        state.lastMobilePollAt = Date.now();
        loadMobileStatus(true);
      }
    }
    // T19b：手机画面每秒刷新（可暂停）；电脑操作页每秒刷新步骤
    phonePollTick();
    computerPollTick();
    // T47：播报结束/被停止后把按钮恢复成「🔊 念」
    speechPollTick();
  }

  function stopCurrentTask() {
    var task = state.task;
    if (!task || !isTaskActive(task.status)) {
      return;
    }
    stopTaskBtn.disabled = true;
    apiJson("/api/tasks/" + encodeURIComponent(task.id) + "/stop", "POST", {})
      .then(function (data) {
        if (data.task) {
          state.task = data.task;
          renderTask();
        }
        toast("已停止任务");
        loadTaskOverview();
        if (state.activeId) {
          loadMessages(state.activeId).catch(function () {});
        }
        return refreshTask(task.id);
      })
      .catch(function (err) {
        renderTask();
        toast("停止失败：" + (err && err.message ? err.message : "网络错误"));
      });
  }

  function retryCurrentTask() {
    var task = state.task;
    if (!task) {
      return;
    }
    // T47：重生成前先停掉旧的朗读
    stopSpeakRequest(true);
    retryTaskBtn.disabled = true;
    apiJson("/api/tasks/" + encodeURIComponent(task.id) + "/retry", "POST", {})
      .then(function (data) {
        if (data.task) {
          state.task = data.task;
          state.steps = [];
          state.expandedSteps = {};
          renderTask();
        }
        toast("已重新开始任务");
        loadTaskOverview();
        if (state.activeId) {
          loadMessages(state.activeId).catch(function () {});
          loadSessions().catch(function () {});
        }
        if (data.task) {
          return refreshTask(data.task.id);
        }
        return null;
      })
      .catch(function (err) {
        renderTask();
        toast("重试失败：" + (err && err.message ? err.message : "网络错误"));
      });
  }

  function selectSession(id) {
    closeMentionPopover();
    if (groupModeEntry) { setTimeout(syncGroupModeEntry, 0); }
    state.activeId = id;
    state.taskPinnedId = null;
    saveActiveId(id);
    state.messages = [];
    state.messagesSig = "";
    state.messagesSessionId = "";
    state.stats.sessionId = "";
    state.stats.data = null;
    state.task = null;
    state.steps = [];
    state.expandedSteps = {};
    renderSessions();
    renderChat();
    renderTask();
    renderTaskOverview();
    loadSessionStats(id);
    loadMessages(id).catch(function (err) {
      toast("加载消息失败：" + err.message);
    });
    loadSessionTasks(id);
  }

  function createSessionRemote(agentId) {
    var payload = {};
    if (agentId) {
      payload.agent_id = agentId;
    }
    return apiJson("/api/sessions", "POST", payload).then(function (data) {
      var session = data.session;
      state.sessions.unshift(session);
      state.activeId = session.id;
      state.taskPinnedId = null;
      saveActiveId(session.id);
      if (agentId && session && session.id) {
        state.sessionAgents[session.id] = agentId;
        saveSessionAgents();
      }
      state.messages = [];
      state.messagesSig = "";
      state.messagesSessionId = session && session.id ? session.id : "";
      state.stats.sessionId = "";
      state.stats.data = null;
      state.task = null;
      state.steps = [];
      state.expandedSteps = {};
      renderSessions();
      renderChat();
      renderTask();
      renderAgents();
      loadSessionStats(session.id);
      return session;
    });
  }

  function ensureActiveSession() {
    var session = activeSession();
    if (session) {
      return Promise.resolve(session);
    }
    return createSessionRemote();
  }

  function setSending(flag) {
    state.sending = flag;
    sendBtn.disabled = flag;
  }

  function sendMessage() {
    if (state.sending) {
      return;
    }
    var text = messageInput.value.trim();
    var attachments = state.pending.slice();
    if (!text && attachments.length === 0) {
      return;
    }

    if (coordinatorToggle && coordinatorToggle.checked) {
      if (!text) {
        toast("请先输入一句话任务");
        return;
      }
      sendCoordinator(text);
      return;
    }

    setSending(true);
    var targetId = null;
    var isGroupRequest = false;
    closeMentionPopover();

    ensureActiveSession().then(function (session) {
      targetId = session.id;
      isGroupRequest = session.kind === "group";
      var payload = { content: text, attachments: attachments };
      if (!isGroupRequest) {
        var agentId = agentForSession(session.id);
        if (agentId) {
          payload.agent_id = agentId;
        }
      } else if (!attachments.length) {
        // T33 群聊：只传 content、不传 agent_id，让后端按 @名字 解析派活
        payload = { content: text };
      }
      return apiJson(
        "/api/sessions/" + encodeURIComponent(session.id) + "/messages",
        "POST",
        payload
      );
    }).then(function (data) {
      messageInput.value = "";
      state.pending = [];
      autoResize();
      renderPending();

      if (data.session) {
        updateSessionLocal(data.session);
      }
      if (isGroupRequest) {
        registerGroupSendTasks(targetId, data);
      }
      if (state.activeId === targetId) {
        state.messages = state.messages.concat(Array.isArray(data.messages) ? data.messages : []);
        state.messagesSig = "";
        renderChat();
        loadSessionStats(targetId);
      }
      if (isGroupRequest) {
        loadTaskOverview();
      } else if (data.task) {
        state.taskPinnedId = null;
        state.task = data.task;
        state.steps = [];
        state.expandedSteps = {};
        renderTask();
        refreshTask(data.task.id);
        loadTaskOverview();
      }
      return loadSessions();
    }).then(function () {
      setSending(false);
    }, function (err) {
      setSending(false);
      toast(err && err.message ? err.message : "发送失败");
    });
  }

  function readFileBase64(file) {
    return new Promise(function (resolve, reject) {
      var reader = new FileReader();
      reader.onload = function () {
        var result = String(reader.result || "");
        var comma = result.indexOf(",");
        resolve(comma >= 0 ? result.slice(comma + 1) : result);
      };
      reader.onerror = function () {
        reject(new Error("读取文件失败：" + file.name));
      };
      reader.readAsDataURL(file);
    });
  }

  function uploadOne(sessionId, file) {
    if (file.size > MAX_FILE_BYTES) {
      return Promise.reject(new Error("文件超过 20MB 上限：" + file.name));
    }
    return readFileBase64(file).then(function (b64) {
      return apiJson(
        "/api/sessions/" + encodeURIComponent(sessionId) + "/attachments",
        "POST",
        { name: file.name, data: b64 }
      );
    }).then(function (data) {
      return data.attachment;
    });
  }

  function uploadFiles(fileList) {
    var files = Array.prototype.slice.call(fileList || []);
    if (!files.length) {
      return;
    }
    ensureActiveSession().then(function (session) {
      var chain = Promise.resolve();
      files.forEach(function (file) {
        chain = chain.then(function () {
          return uploadOne(session.id, file).then(function (att) {
            state.pending.push(att);
            renderPending();
            toast("已添加附件：" + att.name);
          });
        });
      });
      return chain;
    }).catch(function (err) {
      toast(err && err.message ? err.message : "上传失败");
    });
  }

  // ---------- T11 Git 集成 ----------

  function platformDefaultBase(platform) {
    if (platform === "gitee") {
      return "https://gitee.com/api/v5";
    }
    if (platform === "gitlab") {
      return "https://gitlab.com/api/v4";
    }
    return "https://api.github.com";
  }

  function platformDefaultBranch(platform) {
    if (platform === "gitee") {
      return "master";
    }
    return "main";
  }

  function findGitRemote(id) {
    for (var i = 0; i < state.gitRemotes.length; i += 1) {
      if (state.gitRemotes[i].id === id) {
        return state.gitRemotes[i];
      }
    }
    return null;
  }

  function formatIssueTime(value) {
    if (!value) {
      return "";
    }
    var d = new Date(value);
    if (isNaN(d.getTime())) {
      return String(value);
    }
    return d.getFullYear() + "-" + pad2(d.getMonth() + 1) + "-" + pad2(d.getDate()) +
      " " + pad2(d.getHours()) + ":" + pad2(d.getMinutes());
  }

  function loadGitRemotes() {
    return api("/api/git/remotes").then(function (data) {
      state.gitRemotes = Array.isArray(data.remotes) ? data.remotes : [];
      if (state.gitActiveRemoteId && !findGitRemote(state.gitActiveRemoteId)) {
        state.gitActiveRemoteId = null;
        state.gitIssues = [];
        state.gitIssuesFor = null;
      }
      if (!state.gitActiveRemoteId && state.gitRemotes.length) {
        state.gitActiveRemoteId = state.gitRemotes[0].id;
      }
      renderGitRemotes();
      renderGitIssues();
      if (state.view === "git" && state.gitActiveRemoteId &&
          state.gitIssuesFor !== state.gitActiveRemoteId && !state.gitIssueLoading) {
        loadGitIssues();
      }
      return state.gitRemotes;
    });
  }

  function selectGitRemote(id) {
    if (!id) {
      return;
    }
    state.gitActiveRemoteId = id;
    state.gitIssues = [];
    state.gitIssuesFor = null;
    state.gitIssueError = "";
    renderGitRemotes();
    loadGitIssues();
  }

  function renderGitRemotes() {
    gitRemoteList.textContent = "";
    var remotes = state.gitRemotes || [];
    if (!remotes.length) {
      gitRemoteList.appendChild(makeEl(
        "li",
        "git-empty",
        "还没有远程仓库，点击「添加」配置 GitHub / Gitee / GitLab"
      ));
      return;
    }
    remotes.forEach(function (remote) {
      var li = makeEl("li", "git-remote-item");
      li.dataset.id = remote.id;
      if (remote.id === state.gitActiveRemoteId) {
        li.classList.add("active");
      }
      var main = makeEl(
        "button",
        "git-remote-main",
        (remote.platform_label || remote.platform || "Git") + " · " +
          (remote.owner || "") + "/" + (remote.repo || "")
      );
      main.type = "button";
      main.dataset.action = "select";
      li.appendChild(main);
      li.appendChild(makeEl(
        "div",
        "git-remote-sub",
        (remote.base_url || "") + " · 令牌" +
          (remote.token_status || (remote.token_configured ? "已配置" : "未配置")) +
          " · 默认分支 " + (remote.default_branch || "")
      ));
      var acts = makeEl("div", "git-remote-acts");
      [["test", "测连接"], ["edit", "编辑"], ["delete", "删除"]].forEach(function (pair) {
        var btn = makeEl(
          "button",
          "git-remote-act" + (pair[0] === "delete" ? " danger" : ""),
          pair[1]
        );
        btn.type = "button";
        btn.dataset.action = pair[0];
        acts.appendChild(btn);
      });
      li.appendChild(acts);
      gitRemoteList.appendChild(li);
    });
  }

  function openGitRemoteForm(remote) {
    gitRemoteId.value = remote ? remote.id : "";
    gitPlatform.value = remote ? (remote.platform || "github") : "github";
    gitOwner.value = remote ? (remote.owner || "") : "";
    gitRepo.value = remote ? (remote.repo || "") : "";
    gitBaseUrl.value = remote ? (remote.base_url || "") : "";
    gitBaseUrl.placeholder = platformDefaultBase(gitPlatform.value);
    gitToken.value = "";
    gitToken.placeholder = remote && remote.token_configured
      ? "已配置，留空表示不修改"
      : "只保存在本机机密文件";
    gitDefaultBranch.value = remote ? (remote.default_branch || "") : "";
    gitDefaultBranch.placeholder = platformDefaultBranch(gitPlatform.value);
    gitRemoteForm.hidden = false;
    gitOwner.focus();
  }

  function saveGitRemote(event) {
    if (event) {
      event.preventDefault();
    }
    var payload = {
      platform: gitPlatform.value,
      owner: gitOwner.value.trim(),
      repo: gitRepo.value.trim(),
      base_url: gitBaseUrl.value.trim(),
      default_branch: gitDefaultBranch.value.trim()
    };
    if (gitRemoteId.value) {
      payload.id = gitRemoteId.value;
    }
    if (gitToken.value.trim()) {
      payload.token = gitToken.value.trim();
    }
    gitRemoteForm.hidden = true;
    apiJson("/api/git/remotes", "POST", payload).then(function (data) {
      toast("已保存远程仓库");
      return loadGitRemotes().then(function () {
        if (data.remote && data.remote.id) {
          state.gitActiveRemoteId = data.remote.id;
          renderGitRemotes();
          loadGitIssues();
        }
      });
    }, function (err) {
      gitRemoteForm.hidden = false;
      toast("保存失败：" + (err && err.message ? err.message : "网络错误"));
    });
  }

  function testGitRemote(id) {
    var remote = findGitRemote(id);
    if (!remote) {
      return;
    }
    toast("正在测试连接…");
    apiJson("/api/git/test", "POST", { id: id }).then(function (data) {
      toast(data.message || (data.ok ? "连接成功" : "连接失败"));
    }, function (err) {
      toast("测试失败：" + (err && err.message ? err.message : "网络错误"));
    });
  }

  function deleteGitRemote(id) {
    var remote = findGitRemote(id);
    if (!remote) {
      return;
    }
    var label = (remote.owner || "") + "/" + (remote.repo || "");
    if (!window.confirm("确定删除远程仓库「" + label + "」吗？令牌也会一起删掉。")) {
      return;
    }
    api("/api/git/remotes?id=" + encodeURIComponent(id), { method: "DELETE" }).then(function () {
      if (state.gitActiveRemoteId === id) {
        state.gitActiveRemoteId = null;
        state.gitIssues = [];
        state.gitIssuesFor = null;
      }
      toast("已删除远程仓库");
      return loadGitRemotes();
    }).catch(function (err) {
      toast("删除失败：" + (err && err.message ? err.message : "网络错误"));
    });
  }

  function loadGitIssues() {
    var rid = state.gitActiveRemoteId;
    if (!rid) {
      state.gitIssues = [];
      renderGitIssues();
      return Promise.resolve();
    }
    state.gitIssueLoading = true;
    state.gitIssueError = "";
    renderGitIssues();
    var stateValue = gitIssueState.value || "open";
    return api(
      "/api/git/issues?remote_id=" + encodeURIComponent(rid) +
      "&state=" + encodeURIComponent(stateValue)
    ).then(function (data) {
      if (state.gitActiveRemoteId !== rid) {
        return;
      }
      state.gitIssues = Array.isArray(data.issues) ? data.issues : [];
      state.gitIssuesFor = rid;
      state.gitIssueLoading = false;
      renderGitIssues();
    }, function (err) {
      if (state.gitActiveRemoteId !== rid) {
        return;
      }
      state.gitIssueLoading = false;
      state.gitIssues = [];
      state.gitIssueError = err && err.message ? err.message : "网络错误";
      renderGitIssues();
      toast("加载 issue 失败：" + state.gitIssueError);
    });
  }

  function renderGitIssues() {
    var remote = findGitRemote(state.gitActiveRemoteId);
    gitIssuesTitle.textContent = remote
      ? "Issue 列表 · " + (remote.owner || "") + "/" + (remote.repo || "")
      : "Issue 列表";
    gitIssueList.textContent = "";
    if (!state.gitActiveRemoteId) {
      gitIssueList.appendChild(makeEl("div", "git-empty", "先在左侧选择或添加一个远程仓库"));
      return;
    }
    if (state.gitIssueLoading) {
      gitIssueList.appendChild(makeEl("div", "git-empty", "正在加载 issue…"));
      return;
    }
    if (state.gitIssueError) {
      gitIssueList.appendChild(makeEl("div", "git-empty", "加载失败：" + state.gitIssueError));
      return;
    }
    var issues = state.gitIssues || [];
    if (!issues.length) {
      gitIssueList.appendChild(makeEl("div", "git-empty", "这个仓库暂时没有符合条件的 issue"));
      return;
    }
    issues.forEach(function (issue) {
      var card = makeEl("div", "git-issue");
      var top = makeEl("div", "git-issue-top");
      top.appendChild(makeEl("span", "git-issue-num", "#" + (issue.number || "")));
      top.appendChild(makeEl("span", "git-issue-title", issue.title || "未命名 issue"));
      card.appendChild(top);
      var labels = Array.isArray(issue.labels) ? issue.labels : [];
      if (labels.length) {
        var labelWrap = makeEl("div", "git-issue-labels");
        labels.forEach(function (label) {
          labelWrap.appendChild(makeEl("span", "git-issue-label", String(label)));
        });
        card.appendChild(labelWrap);
      }
      var meta = makeEl("div", "git-issue-meta");
      meta.appendChild(makeEl("span", "", "作者：" + (issue.author || "未知")));
      meta.appendChild(makeEl("span", "", "更新：" + formatIssueTime(issue.updated)));
      var btn = makeEl("button", "task-btn", "开成任务");
      btn.type = "button";
      btn.dataset.action = "to-task";
      btn.dataset.number = String(issue.number || "");
      meta.appendChild(btn);
      card.appendChild(meta);
      gitIssueList.appendChild(card);
    });
  }

  function createTaskFromIssue(btn, number) {
    var rid = state.gitActiveRemoteId;
    if (!rid || !number) {
      return;
    }
    btn.disabled = true;
    var payload = {
      remote_id: rid,
      number: Number(number),
      dir: gitTaskDir.value.trim(),
      branch: gitIssueBranch.checked
    };
    apiJson("/api/git/issue-to-task", "POST", payload).then(function (data) {
      btn.disabled = false;
      toast("已开成任务" + (data.branch ? "，分支 " + data.branch : ""));
      if (data.session) {
        updateSessionLocal(data.session);
      }
      loadSessions().catch(function () {});
      loadTaskOverview();
      if (data.task) {
        state.taskPinnedId = data.task.id;
        state.task = data.task;
        state.steps = [];
        state.expandedSteps = {};
        state.gitTaskId = null;
        renderTask();
        renderTaskOverview();
        refreshTask(data.task.id);
        if (state.view !== "task") {
          setView("task");
        }
      }
    }, function (err) {
      btn.disabled = false;
      toast("开成任务失败：" + (err && err.message ? err.message : "网络错误"));
    });
  }

  function renderGitTask() {
    var task = state.task;
    if (!task) {
      gitTaskBox.hidden = true;
      return;
    }
    gitTaskBox.hidden = false;
    if (state.gitTaskId !== task.id) {
      state.gitTaskId = task.id;
      state.gitPrOpen = false;
      state.gitCi = null;
      state.gitBusy = false;
      gitPrForm.hidden = true;
    }
    var meta = task.meta || {};
    var issue = meta.issue || null;
    var branch = task.branch || meta.git_branch || (issue && issue.branch) ||
      ("ar-" + (task.id || ""));
    var noteText = issue && issue.number
      ? "来自 Issue #" + issue.number + "：" + (issue.title || "") + " · 分支 " + branch
      : "当前分支：" + branch;
    gitTaskNote.hidden = false;
    gitTaskNote.textContent = noteText;
    gitBranchBtn.disabled = !!state.gitBusy;
    gitPrDraftBtn.disabled = !!state.gitBusy;
    gitCiBtn.disabled = !!state.gitBusy;
    gitPrCreateBtn.disabled = !!state.gitBusy;
    gitPrForm.hidden = !state.gitPrOpen;
    renderGitCi();
  }

  function renderGitCi() {
    if (!state.gitCi) {
      gitCiBox.hidden = true;
      gitCiBox.textContent = "";
      return;
    }
    var ci = state.gitCi;
    gitCiBox.hidden = false;
    gitCiBox.textContent = "";
    var head = makeEl("div", "git-ci-head");
    head.appendChild(makeEl("span", "", "CI 状态"));
    var chipClass = "git-ci-state";
    if (ci.state === "failure") {
      chipClass += " is-failure";
    } else if (ci.state === "success") {
      chipClass += " is-success";
    }
    head.appendChild(makeEl("span", chipClass, ci.state_label || ci.state || "未知"));
    if (ci.branch) {
      head.appendChild(makeEl("span", "git-remote-sub", "分支 " + ci.branch));
    }
    gitCiBox.appendChild(head);
    gitCiBox.appendChild(makeEl("div", "git-ci-summary", ci.summary || ""));
    var jobs = Array.isArray(ci.failed_jobs) ? ci.failed_jobs : [];
    jobs.forEach(function (job) {
      var card = makeEl("div", "git-ci-job");
      card.appendChild(makeEl("div", "git-ci-job-name", job.name || "失败作业"));
      card.appendChild(makeEl("pre", "git-ci-tail", job.tail || ""));
      gitCiBox.appendChild(card);
    });
    if (ci.state === "failure") {
      var acts = makeEl("div", "git-ci-actions");
      var btn = makeEl("button", "task-btn primary", "发回给它改");
      btn.type = "button";
      btn.dataset.action = "ci-send";
      btn.disabled = !!state.gitBusy;
      acts.appendChild(btn);
      gitCiBox.appendChild(acts);
    }
  }

  function createGitBranchForTask() {
    var task = state.task;
    if (!task || state.gitBusy) {
      return;
    }
    state.gitBusy = true;
    renderGitTask();
    apiJson("/api/git/branch", "POST", { task_id: task.id }).then(function (data) {
      state.gitBusy = false;
      if (state.task && state.task.id === task.id && data.branch) {
        state.task.branch = state.task.branch || data.branch;
        state.task.meta = state.task.meta || {};
        state.task.meta.git_branch = data.branch;
      }
      renderGitTask();
      toast("已创建分支：" + (data.branch || ""));
    }, function (err) {
      state.gitBusy = false;
      renderGitTask();
      toast("建分支失败：" + (err && err.message ? err.message : "网络错误"));
    });
  }

  function openGitPrDraft() {
    var task = state.task;
    if (!task || state.gitBusy) {
      return;
    }
    state.gitBusy = true;
    renderGitTask();
    apiJson("/api/git/pr-draft", "POST", { task_id: task.id }).then(function (data) {
      state.gitBusy = false;
      state.gitPrOpen = true;
      gitPrTitle.value = data.title || "";
      gitPrBody.value = data.body || "";
      renderGitTask();
      toast(data.source === "model" ? "已用模型润色 PR 草稿" : "已生成 PR 草稿，可编辑后创建");
      gitPrTitle.focus();
    }, function (err) {
      state.gitBusy = false;
      renderGitTask();
      toast("生成 PR 草稿失败：" + (err && err.message ? err.message : "网络错误"));
    });
  }

  function createGitPr() {
    var task = state.task;
    if (!task || state.gitBusy) {
      return;
    }
    var title = gitPrTitle.value.trim();
    var body = gitPrBody.value;
    if (!title) {
      toast("PR 标题不能为空");
      gitPrTitle.focus();
      return;
    }
    if (!window.confirm("确定在远程仓库创建 PR 吗？")) {
      return;
    }
    state.gitBusy = true;
    renderGitTask();
    apiJson("/api/git/pr", "POST", {
      task_id: task.id,
      title: title,
      body: body,
      confirm: true
    }).then(function (data) {
      state.gitBusy = false;
      state.gitPrOpen = false;
      renderGitTask();
      toast(data.url ? "已创建 PR：" + data.url : "已创建 PR");
    }, function (err) {
      state.gitBusy = false;
      renderGitTask();
      toast("创建 PR 失败：" + (err && err.message ? err.message : "网络错误"));
    });
  }

  function loadGitCi() {
    var task = state.task;
    if (!task || state.gitBusy) {
      return;
    }
    state.gitBusy = true;
    renderGitTask();
    api("/api/git/ci?task_id=" + encodeURIComponent(task.id)).then(function (data) {
      state.gitBusy = false;
      if (state.task && state.task.id === task.id) {
        state.gitCi = data;
      }
      renderGitTask();
      toast("CI 状态：" + (data.state_label || data.state || "未知"));
    }, function (err) {
      state.gitBusy = false;
      renderGitTask();
      toast("查 CI 失败：" + (err && err.message ? err.message : "网络错误"));
    });
  }

  function sendGitCiBack() {
    var task = state.task;
    if (!task || state.gitBusy) {
      return;
    }
    state.gitBusy = true;
    renderGitTask();
    apiJson("/api/git/ci/send", "POST", { task_id: task.id }).then(function (data) {
      state.gitBusy = false;
      renderGitTask();
      toast(data.resumed ? "已把失败摘要发回原 CLI 会话续跑" : "已把失败摘要发回给它续跑");
      loadTaskOverview();
      if (state.activeId && data.task && data.task.session_id === state.activeId) {
        loadMessages(state.activeId).catch(function () {});
      }
    }, function (err) {
      state.gitBusy = false;
      renderGitTask();
      toast("发回修改失败：" + (err && err.message ? err.message : "网络错误"));
    });
  }

  // ---------- T14a 手机接入与通知 ----------

  function applyMobileData(data) {
    var m = state.mobile;
    m.enabled = !!data.enabled;
    m.port = data.port || null;
    m.addresses = Array.isArray(data.addresses) ? data.addresses : [];
    m.urls = Array.isArray(data.urls) ? data.urls : [];
    m.url = data.url || "";
    m.pairing_code = data.pairing_code || "";
    m.expires_at = data.expires_at || 0;
    m.ttl_seconds = data.ttl_seconds || 300;
    m.pairing_expired = !!data.pairing_expired;
    m.qr_svg = data.qr_svg || "";
    m.devices = Array.isArray(data.devices) ? data.devices : [];
    renderMobile();
  }

  function loadMobileStatus(silent) {
    return api("/api/mobile/status").then(function (data) {
      applyMobileData(data);
    }, function (err) {
      if (!silent) {
        toast("读取手机接入状态失败：" + (err && err.message ? err.message : "网络错误"));
      }
    });
  }

  function updateMobileCountdown() {
    var m = state.mobile;
    if (!m.enabled) {
      return;
    }
    if (!m.pairing_code || !m.expires_at) {
      mobileCountdown.textContent = m.pairing_expired ? "已过期，请重新生成" : "还没有配对码";
      mobileCountdown.classList.add("is-expired");
      return;
    }
    var remain = m.expires_at - Date.now();
    if (remain <= 0) {
      mobileCountdown.textContent = "已过期，请重新生成";
      mobileCountdown.classList.add("is-expired");
      return;
    }
    var sec = Math.ceil(remain / 1000);
    mobileCountdown.textContent = "剩余 " + pad2(Math.floor(sec / 60)) + ":" + pad2(sec % 60);
    mobileCountdown.classList.remove("is-expired");
  }

  function renderMobile() {
    var m = state.mobile;
    mobileState.textContent = m.enabled
      ? ("已开启" + (m.port ? " · 端口 " + m.port : ""))
      : "未开启";
    mobileState.classList.toggle("is-on", m.enabled);
    mobileEnableBtn.hidden = m.enabled;
    mobileDisableBtn.hidden = !m.enabled;
    mobileNewCodeBtn.hidden = !m.enabled;
    mobileEnableBtn.disabled = m.enabled || state.mobileBusy;
    mobileDisableBtn.disabled = state.mobileBusy;
    mobileNewCodeBtn.disabled = state.mobileBusy;
    mobileBox.hidden = !m.enabled;

    mobileAddresses.textContent = "";
    if (m.enabled) {
      var urls = m.urls && m.urls.length ? m.urls : [];
      if (!urls.length) {
        mobileAddresses.appendChild(makeEl("div", "settings-hint", "没有找到局域网地址，请检查网络连接"));
      } else {
        urls.forEach(function (url) {
          mobileAddresses.appendChild(makeEl("div", "mobile-address", url));
        });
      }
    }

    if (state.mobileQrRendered !== m.qr_svg) {
      state.mobileQrRendered = m.qr_svg;
      // 二维码是本地生成的 SVG 字符串，按 DOM 解析后插入节点（不拼字符串）
      mobileQr.textContent = "";
      if (m.qr_svg && typeof window.DOMParser === "function") {
        var qrDoc = new window.DOMParser().parseFromString(m.qr_svg, "image/svg+xml");
        var qrEl = qrDoc && qrDoc.documentElement;
        if (qrEl && qrEl.nodeName.toLowerCase() === "svg") {
          mobileQr.appendChild(document.importNode(qrEl, true));
        }
      }
    }
    mobileQr.hidden = !m.enabled || !m.qr_svg;

    if (m.enabled) {
      mobileCode.textContent = m.pairing_code || "------";
      updateMobileCountdown();
    } else {
      mobileCode.textContent = "";
      mobileCountdown.textContent = "";
      mobileCountdown.classList.remove("is-expired");
    }

    mobileDevices.textContent = "";
    var devices = m.devices || [];
    if (!devices.length) {
      mobileDevices.appendChild(makeEl("li", "settings-hint", "还没有配对设备"));
    } else {
      devices.forEach(function (device) {
        var li = makeEl("li", "mobile-device");
        li.dataset.id = device.id || "";
        var main = makeEl("div", "mobile-device-main");
        main.appendChild(makeEl("span", "mobile-device-name", device.device_name || "手机"));
        main.appendChild(makeEl("span", "mobile-device-sub",
          "配对时间 " + (formatIssueTime(device.paired_at) || "未知") +
          " · 最后在线 " + (formatIssueTime(device.last_seen) || "从未")));
        li.appendChild(main);
        var btn = makeEl("button", "task-btn danger", "删除");
        btn.type = "button";
        btn.dataset.action = "delete-device";
        btn.dataset.id = device.id || "";
        li.appendChild(btn);
        mobileDevices.appendChild(li);
      });
    }
  }

  function enableMobile() {
    if (state.mobileBusy) {
      return;
    }
    state.mobileBusy = true;
    renderMobile();
    apiJson("/api/mobile/enable", "POST", {}).then(function (data) {
      state.mobileBusy = false;
      applyMobileData(data);
      toast("已允许手机接入");
    }, function (err) {
      state.mobileBusy = false;
      renderMobile();
      toast("开启失败：" + (err && err.message ? err.message : "网络错误"));
    });
  }

  function disableMobile() {
    if (state.mobileBusy) {
      return;
    }
    state.mobileBusy = true;
    renderMobile();
    apiJson("/api/mobile/disable", "POST", {}).then(function (data) {
      state.mobileBusy = false;
      applyMobileData(data);
      toast("已关闭手机接入");
    }, function (err) {
      state.mobileBusy = false;
      renderMobile();
      toast("关闭失败：" + (err && err.message ? err.message : "网络错误"));
    });
  }

  function newPairingCode() {
    if (state.mobileBusy) {
      return;
    }
    state.mobileBusy = true;
    renderMobile();
    apiJson("/api/mobile/pairing-code", "POST", {}).then(function (data) {
      state.mobileBusy = false;
      applyMobileData(data);
      toast("已生成新配对码");
    }, function (err) {
      state.mobileBusy = false;
      renderMobile();
      toast("生成失败：" + (err && err.message ? err.message : "网络错误"));
    });
  }

  function revokeDevice(id, name) {
    if (!id) {
      return;
    }
    if (!window.confirm("确定删除已配对设备「" + (name || "手机") + "」吗？它的令牌会立刻失效。")) {
      return;
    }
    api("/api/mobile/devices?id=" + encodeURIComponent(id), { method: "DELETE" }).then(function (data) {
      state.mobile.devices = Array.isArray(data.devices) ? data.devices : [];
      renderMobile();
      toast("已删除设备");
    }).catch(function (err) {
      toast("删除失败：" + (err && err.message ? err.message : "网络错误"));
    });
  }

  function findNotifyTarget(id) {
    for (var i = 0; i < state.notifyTargets.length; i += 1) {
      if (state.notifyTargets[i].id === id) {
        return state.notifyTargets[i];
      }
    }
    return null;
  }

  function notifyEventLabel(event) {
    if (event === "done") { return "任务完成"; }
    if (event === "failed") { return "任务失败"; }
    if (event === "needs_human") { return "需要人工确认"; }
    if (event === "stuck") { return "看起来卡住"; }
    if (event === "test") { return "测试通知"; }
    return event || "通知";
  }

  function renderNotifications() {
    var rows = notifyBuiltin.querySelectorAll(".notify-row");
    for (var i = 0; i < rows.length; i += 1) {
      var row = rows[i];
      var kind = row.dataset.kind;
      var target = findNotifyTarget(kind);
      var configured = !!(target && target.configured);
      var stateEl = row.querySelector('[data-role="state"]');
      if (stateEl) {
        stateEl.textContent = configured ? "已配置" : "未配置";
        stateEl.classList.toggle("is-on", configured);
      }
      var input = row.querySelector('[data-role="url"]');
      if (input) {
        input.placeholder = configured
          ? "已配置（只保存在本机，粘贴新地址可替换）"
          : "粘贴 webhook 地址（只保存在本机）";
      }
    }

    notifyCustomList.textContent = "";
    var customs = (state.notifyTargets || []).filter(function (t) {
      return t.kind === "custom";
    });
    if (!customs.length) {
      notifyCustomList.appendChild(makeEl("li", "settings-hint", "还没有自定义 webhook"));
    } else {
      customs.forEach(function (target) {
        var li = makeEl("li", "notify-custom-item");
        li.dataset.id = target.id || "";
        var main = makeEl("div", "notify-custom-main");
        main.appendChild(makeEl("span", "notify-custom-name", target.name || "自定义 webhook"));
        main.appendChild(makeEl("span", "notify-custom-sub",
          (target.format_label || target.format || "通用文本") + " · " +
          (target.configured ? "已配置" : "未配置")));
        li.appendChild(main);
        var btn = makeEl("button", "task-btn danger", "删除");
        btn.type = "button";
        btn.dataset.action = "delete-custom";
        btn.dataset.id = target.id || "";
        li.appendChild(btn);
        notifyCustomList.appendChild(li);
      });
    }

    notifyRecords.textContent = "";
    var records = state.notifyRecords || [];
    if (!records.length) {
      notifyRecords.appendChild(makeEl("li", "settings-hint", "还没有发送记录"));
      return;
    }
    records.forEach(function (rec) {
      var li = makeEl("li", "notify-record");
      var head = makeEl("div", "notify-record-head");
      head.appendChild(makeEl("span", "notify-record-target", rec.target_name || rec.kind || "通知"));
      head.appendChild(makeEl("span", "notify-record-result " + (rec.ok ? "is-ok" : "is-fail"),
        (rec.ok ? "成功" : "失败") + "（" + (rec.attempts || 0) + " 次）"));
      head.appendChild(makeEl("span", "notify-record-time", formatIssueTime(rec.ts)));
      li.appendChild(head);
      var line = makeEl("div", "notify-custom-sub",
        "[" + notifyEventLabel(rec.event) + "]" + (rec.title ? " " + rec.title : ""));
      li.appendChild(line);
      if (rec.error) {
        li.appendChild(makeEl("div", "notify-record-error", "失败原因：" + rec.error));
      }
      notifyRecords.appendChild(li);
    });
  }

  function applyNotifyData(data) {
    state.notifyTargets = Array.isArray(data.targets) ? data.targets : [];
    state.notifyRecords = Array.isArray(data.records) ? data.records : [];
    renderNotifications();
  }

  function loadNotifications() {
    return api("/api/notifications").then(function (data) {
      applyNotifyData(data);
    }, function (err) {
      toast("加载通知设置失败：" + (err && err.message ? err.message : "网络错误"));
    });
  }

  function saveBuiltinNotify(kind, action, row) {
    var input = row.querySelector('[data-role="url"]');
    var url = input ? input.value.trim() : "";
    if (action === "save" && !url) {
      toast("请先粘贴 webhook 地址");
      if (input) { input.focus(); }
      return;
    }
    var payload = { kind: kind };
    if (action === "clear") {
      payload.clear = true;
    } else {
      payload.url = url;
    }
    apiJson("/api/notifications/targets", "POST", payload).then(function (data) {
      if (Array.isArray(data.targets)) {
        state.notifyTargets = data.targets;
        renderNotifications();
      }
      if (input) { input.value = ""; }
      toast(action === "clear" ? "已清除 webhook" : "已保存 webhook");
    }, function (err) {
      toast("保存失败：" + (err && err.message ? err.message : "网络错误"));
    });
  }

  function addCustomNotify(event) {
    if (event) {
      event.preventDefault();
    }
    var name = notifyCustomName.value.trim();
    var url = notifyCustomUrl.value.trim();
    var format = notifyCustomFormat.value || "text";
    if (!name) {
      toast("请填写自定义 webhook 的名字");
      notifyCustomName.focus();
      return;
    }
    if (!url) {
      toast("请填写 webhook 地址");
      notifyCustomUrl.focus();
      return;
    }
    apiJson("/api/notifications/targets", "POST", {
      kind: "custom",
      name: name,
      format: format,
      url: url
    }).then(function (data) {
      if (Array.isArray(data.targets)) {
        state.notifyTargets = data.targets;
        renderNotifications();
      }
      notifyCustomName.value = "";
      notifyCustomUrl.value = "";
      toast("已添加自定义 webhook");
    }, function (err) {
      toast("添加失败：" + (err && err.message ? err.message : "网络错误"));
    });
  }

  function deleteCustomNotify(id, name) {
    if (!id) {
      return;
    }
    if (!window.confirm("确定删除自定义 webhook「" + (name || "") + "」吗？")) {
      return;
    }
    api("/api/notifications/targets?id=" + encodeURIComponent(id), { method: "DELETE" }).then(function (data) {
      if (Array.isArray(data.targets)) {
        state.notifyTargets = data.targets;
        renderNotifications();
      }
      toast("已删除");
    }).catch(function (err) {
      toast("删除失败：" + (err && err.message ? err.message : "网络错误"));
    });
  }

  function testNotification() {
    if (state.notifyBusy) {
      return;
    }
    state.notifyBusy = true;
    notifyTestBtn.disabled = true;
    apiJson("/api/notifications/test", "POST", {}).then(function (data) {
      state.notifyBusy = false;
      notifyTestBtn.disabled = false;
      if (Array.isArray(data.records)) {
        state.notifyRecords = data.records;
        renderNotifications();
      }
      if (data.ok) {
        toast("测试通知已发送");
      } else {
        var failed = null;
        (data.results || []).forEach(function (r) {
          if (!r.ok && !failed) { failed = r; }
        });
        toast("测试通知发送失败：" + (failed && failed.error ? failed.error : "请查看最近发送记录"));
      }
    }, function (err) {
      state.notifyBusy = false;
      notifyTestBtn.disabled = false;
      toast("发送失败：" + (err && err.message ? err.message : "网络错误"));
    });
  }

  // ---------- T14b 远程主机（SSH） ----------

  function findRemoteHost(id) {
    for (var i = 0; i < state.remoteHosts.length; i += 1) {
      if (state.remoteHosts[i].id === id) {
        return state.remoteHosts[i];
      }
    }
    return null;
  }

  function syncRemoteAuthFields(authSelect, keyField, passField) {
    var isPassword = authSelect && authSelect.value === "password";
    if (keyField) {
      keyField.hidden = isPassword;
    }
    if (passField) {
      passField.hidden = !isPassword;
    }
  }

  function renderRemoteRunHosts() {
    if (!remoteRunHost) {
      return;
    }
    var previous = remoteRunHost.value;
    remoteRunHost.textContent = "";
    var hosts = state.remoteHosts || [];
    if (!hosts.length) {
      var opt = makeEl("option", "", "还没有远程主机");
      opt.value = "";
      remoteRunHost.appendChild(opt);
      return;
    }
    hosts.forEach(function (host) {
      var option = makeEl(
        "option",
        "",
        (host.name || host.address || "远程主机") + "（" +
          (host.username || "") + "@" + (host.address || "") + "）"
      );
      option.value = host.id;
      remoteRunHost.appendChild(option);
    });
    if (previous && findRemoteHost(previous)) {
      remoteRunHost.value = previous;
    }
  }

  function renderRemoteHosts() {
    if (!remoteHostList) {
      return;
    }
    var hosts = state.remoteHosts || [];
    if (remoteCount) {
      remoteCount.textContent = hosts.length + " 台";
      remoteCount.classList.toggle("is-on", hosts.length > 0);
    }
    remoteHostList.textContent = "";
    if (!hosts.length) {
      remoteHostList.appendChild(makeEl(
        "li",
        "remote-empty",
        "还没有远程主机，可以点「添加主机」或在上面的云主机指引里生成一条记录"
      ));
      renderRemoteRunHosts();
      return;
    }
    hosts.forEach(function (host) {
      var li = makeEl("li", "remote-host-item");
      li.dataset.id = host.id;
      var main = makeEl("div", "remote-host-main");
      main.appendChild(makeEl("div", "remote-host-name", host.name || "未命名主机"));
      main.appendChild(makeEl(
        "div",
        "remote-host-sub",
        (host.username || "") + "@" + (host.address || "") + ":" + (host.port || 22) +
          " · " + (host.auth_label || "密钥文件") + " · " +
          (host.credential_status || (host.credential_configured ? "已配置" : "未配置"))
      ));
      if (host.key_path && host.auth_type === "key") {
        main.appendChild(makeEl("div", "remote-host-sub", "密钥文件：" + host.key_path));
      }
      if (host.note) {
        main.appendChild(makeEl("div", "remote-host-sub", "备注：" + host.note));
      }
      var testResult = state.remoteStatus[host.id];
      if (testResult) {
        var statusLine = testResult.ok
          ? "测连接：成功" + (testResult.system ? " · " + testResult.system : "")
          : "测连接：失败 · " + (testResult.message || "未知原因");
        main.appendChild(makeEl(
          "div",
          "remote-host-status " + (testResult.ok ? "is-ok" : "is-fail"),
          statusLine
        ));
      }
      li.appendChild(main);
      var acts = makeEl("div", "remote-host-acts");
      [["test", "测连接"], ["init", "初始化"], ["edit", "编辑"], ["delete", "删除"]].forEach(function (pair) {
        var btn = makeEl(
          "button",
          "remote-host-act" + (pair[0] === "delete" ? " danger" : ""),
          pair[1]
        );
        btn.type = "button";
        btn.dataset.action = pair[0];
        acts.appendChild(btn);
      });
      li.appendChild(acts);
      remoteHostList.appendChild(li);
    });
    renderRemoteRunHosts();
  }

  function loadRemoteHosts() {
    return api("/api/remote/hosts").then(function (data) {
      state.remoteHosts = Array.isArray(data.hosts) ? data.hosts : [];
      renderRemoteHosts();
      return state.remoteHosts;
    }, function (err) {
      toast("加载远程主机失败：" + (err && err.message ? err.message : "网络错误"));
    });
  }

  function openRemoteHostForm(host, prefill) {
    var data = host || prefill || {};
    remoteHostId.value = host ? (host.id || "") : "";
    remoteHostName.value = data.name || "";
    remoteHostAddress.value = data.address || "";
    remoteHostPort.value = data.port || 22;
    remoteHostUser.value = data.username || "root";
    remoteHostAuth.value = data.auth_type || "key";
    remoteHostKeyPath.value = data.key_path || "";
    remoteHostPassword.value = "";
    remoteHostNote.value = data.note || "";
    remoteHostPassword.placeholder = host && host.credential_configured && host.auth_type === "password"
      ? "已配置，留空表示不修改"
      : "只保存在本机机密文件";
    syncRemoteAuthFields(remoteHostAuth, remoteHostKeyField, remoteHostPassField);
    remoteHostForm.hidden = false;
    remoteHostName.focus();
  }

  function saveRemoteHost(event) {
    if (event) {
      event.preventDefault();
    }
    var payload = {
      name: remoteHostName.value.trim(),
      address: remoteHostAddress.value.trim(),
      port: Number(remoteHostPort.value || 22),
      username: remoteHostUser.value.trim(),
      auth_type: remoteHostAuth.value,
      key_path: remoteHostKeyPath.value.trim(),
      note: remoteHostNote.value.trim()
    };
    if (remoteHostId.value) {
      payload.id = remoteHostId.value;
    }
    if (remoteHostAuth.value === "password" && remoteHostPassword.value.trim()) {
      payload.password = remoteHostPassword.value.trim();
    }
    if (remoteHostAuth.value === "key") {
      payload.key_path = remoteHostKeyPath.value.trim();
    }
    apiJson("/api/remote/hosts", "POST", payload).then(function (data) {
      if (Array.isArray(data.hosts)) {
        state.remoteHosts = data.hosts;
      }
      remoteHostForm.hidden = true;
      renderRemoteHosts();
      toast("已保存远程主机");
    }, function (err) {
      toast("保存失败：" + (err && err.message ? err.message : "网络错误"));
    });
  }

  function testRemoteHost(id) {
    if (!id || state.remoteBusy) {
      return;
    }
    state.remoteBusy = true;
    apiJson("/api/remote/test", "POST", { id: id }).then(function (data) {
      state.remoteBusy = false;
      state.remoteStatus[id] = {
        ok: !!data.ok,
        message: data.message || "",
        system: data.system || data.system_info || ""
      };
      renderRemoteHosts();
      if (data.ok) {
        toast("连接成功" + (data.system ? "：" + data.system : ""));
      } else {
        toast("连接失败：" + (data.message || "未知原因"));
      }
    }, function (err) {
      state.remoteBusy = false;
      if (err && err.message) {
        state.remoteStatus[id] = { ok: false, message: err.message, system: "" };
        renderRemoteHosts();
      }
      toast("测连接失败：" + (err && err.message ? err.message : "网络错误"));
    });
  }

  function deleteRemoteHost(id, name) {
    if (!id) {
      return;
    }
    if (!window.confirm("确定删除远程主机「" + (name || "") + "」吗？保存的密码或私钥也会一起删掉。")) {
      return;
    }
    api("/api/remote/hosts?id=" + encodeURIComponent(id), { method: "DELETE" }).then(function (data) {
      if (Array.isArray(data.hosts)) {
        state.remoteHosts = data.hosts;
      } else {
        state.remoteHosts = state.remoteHosts.filter(function (h) { return h.id !== id; });
      }
      delete state.remoteStatus[id];
      if (state.remoteInitHostId === id) {
        state.remoteInitHostId = null;
        remoteInitBox.hidden = true;
      }
      renderRemoteHosts();
      toast("已删除远程主机");
    }).catch(function (err) {
      toast("删除失败：" + (err && err.message ? err.message : "网络错误"));
    });
  }

  function selectedInitItems() {
    var out = [];
    if (!remoteInitBox) {
      return out;
    }
    var boxes = remoteInitBox.querySelectorAll("[data-init-item]");
    for (var i = 0; i < boxes.length; i += 1) {
      if (boxes[i].checked) {
        out.push(boxes[i].dataset.initItem);
      }
    }
    return out;
  }

  function renderRemoteStepList(container, steps, showLabel) {
    if (!container) {
      return;
    }
    container.textContent = "";
    var list = steps || [];
    if (!list.length) {
      return;
    }
    list.forEach(function (step, index) {
      var li = makeEl("li", "remote-step is-" + (step.status || "done"));
      var head = makeEl("div", "remote-step-head");
      var label = showLabel
        ? ((step.label || step.item || "步骤") + " · ")
        : "";
      var statusText = step.status === "done"
        ? "完成"
        : (step.status === "failed" ? "失败" : (step.status === "skipped" ? "已跳过" : (step.status || "完成")));
      head.appendChild(makeEl("span", "remote-step-title",
        label + "第 " + (index + 1) + " 步 · " + statusText));
      if (step.exit_code !== null && typeof step.exit_code !== "undefined") {
        head.appendChild(makeEl("span", "remote-step-code", "退出码 " + step.exit_code));
      }
      li.appendChild(head);
      if (step.command) {
        li.appendChild(makeEl("pre", "remote-step-cmd", "$ " + step.command));
      }
      var body = step.output || step.message || "";
      if (body) {
        li.appendChild(makeEl("pre", "remote-step-output", body));
      }
      container.appendChild(li);
    });
  }

  function loadRemoteInitPlan() {
    if (!state.remoteInitHostId) {
      toast("请先在主机列表里点「初始化」选择一台主机");
      return;
    }
    var items = selectedInitItems();
    if (!items.length) {
      toast("请至少勾选一项要安装的内容");
      return;
    }
    apiJson("/api/remote/init-plan", "POST", {
      id: state.remoteInitHostId,
      items: items
    }).then(function (data) {
      state.remoteInitPlan = Array.isArray(data.steps) ? data.steps : [];
      remoteInitPlanList.textContent = "";
      state.remoteInitPlan.forEach(function (step, index) {
        var li = makeEl("li", "remote-plan-item");
        li.appendChild(makeEl("div", "remote-plan-title",
          (index + 1) + ". " + (step.label || step.item || "")));
        li.appendChild(makeEl("div", "remote-plan-desc", step.description || ""));
        li.appendChild(makeEl("pre", "remote-step-cmd", "$ " + (step.command || "")));
        remoteInitPlanList.appendChild(li);
      });
      toast("已生成初始化命令清单（未执行）");
    }, function (err) {
      toast("生成清单失败：" + (err && err.message ? err.message : "网络错误"));
    });
  }

  function runRemoteInit() {
    if (!state.remoteInitHostId) {
      toast("请先选择要初始化的主机");
      return;
    }
    var items = selectedInitItems();
    if (!items.length) {
      toast("请至少勾选一项要安装的内容");
      return;
    }
    if (!remoteInitConfirm || !remoteInitConfirm.checked) {
      toast("请先勾选「我已确认要在远程主机上执行这些安装命令」");
      return;
    }
    if (state.remoteBusy) {
      return;
    }
    state.remoteBusy = true;
    remoteInitRunBtn.disabled = true;
    apiJson("/api/remote/init-run", "POST", {
      id: state.remoteInitHostId,
      items: items,
      confirm: true
    }).then(function (data) {
      state.remoteBusy = false;
      remoteInitRunBtn.disabled = false;
      state.remoteInitSteps = Array.isArray(data.steps) ? data.steps : [];
      renderRemoteStepList(remoteInitSteps, state.remoteInitSteps, true);
      toast(data.ok ? "初始化完成" : (data.message || "初始化有步骤失败"));
    }, function (err) {
      state.remoteBusy = false;
      remoteInitRunBtn.disabled = false;
      toast("执行失败：" + (err && err.message ? err.message : "网络错误"));
    });
  }

  function openRemoteInit(id) {
    var host = findRemoteHost(id);
    if (!host) {
      return;
    }
    state.remoteInitHostId = id;
    state.remoteInitPlan = [];
    state.remoteInitSteps = [];
    remoteInitTitle.textContent = "初始化：" + (host.name || host.address || "远程主机");
    remoteInitPlanList.textContent = "";
    remoteInitSteps.textContent = "";
    remoteInitConfirm.checked = false;
    remoteInitBox.hidden = false;
    if (typeof remoteInitBox.scrollIntoView === "function") {
      remoteInitBox.scrollIntoView({ block: "nearest" });
    }
  }

  function probeCloudPort() {
    var address = remoteCloudIp.value.trim();
    var port = Number(remoteCloudPort.value || 22);
    if (!address) {
      toast("请先填写公网 IP");
      remoteCloudIp.focus();
      return;
    }
    remoteProbeResult.textContent = "探测中…";
    remoteProbeResult.className = "remote-probe-result";
    apiJson("/api/remote/probe-port", { address: address, port: port }).then(function (data) {
      remoteProbeResult.textContent = data.message || (data.open ? "端口可以连通" : "端口不通");
      remoteProbeResult.className = "remote-probe-result " + (data.open ? "is-ok" : "is-fail");
      toast(data.message || (data.open ? "端口可以连通" : "端口不通"));
    }, function (err) {
      var message = err && err.message ? err.message : "网络错误";
      remoteProbeResult.textContent = message;
      remoteProbeResult.className = "remote-probe-result is-fail";
      toast("探测失败：" + message);
    });
  }

  function createCloudHost(event) {
    if (event) {
      event.preventDefault();
    }
    var address = remoteCloudIp.value.trim();
    if (!address) {
      toast("请先填写公网 IP");
      remoteCloudIp.focus();
      return;
    }
    var name = remoteCloudName.value.trim() || ("云主机 " + address);
    var username = remoteCloudUser.value.trim() || "root";
    var authType = remoteCloudAuth.value || "key";
    var payload = {
      name: name,
      address: address,
      port: Number(remoteCloudPort.value || 22),
      username: username,
      auth_type: authType,
      key_path: authType === "key" ? remoteCloudKeyPath.value.trim() : "",
      note: "来自云主机快速指引"
    };
    if (authType === "password" && remoteCloudPassword.value.trim()) {
      payload.password = remoteCloudPassword.value.trim();
    }
    apiJson("/api/remote/hosts", "POST", payload).then(function (data) {
      if (Array.isArray(data.hosts)) {
        state.remoteHosts = data.hosts;
      } else if (data.host) {
        state.remoteHosts.unshift(data.host);
      }
      renderRemoteHosts();
      remoteCloudName.value = "";
      remoteCloudPassword.value = "";
      remoteProbeResult.textContent = "";
      remoteProbeResult.className = "remote-probe-result";
      toast("已生成主机记录");
    }, function (err) {
      toast("生成失败：" + (err && err.message ? err.message : "网络错误"));
    });
  }

  function runRemoteCommand() {
    var hostId = remoteRunHost ? remoteRunHost.value : "";
    var remoteDir = remoteRunDir.value.trim();
    var cmd = remoteRunCmd.value.trim();
    if (!hostId) {
      toast("请先添加并选择一台远程主机");
      return;
    }
    if (!remoteDir) {
      toast("请填写远端目录");
      remoteRunDir.focus();
      return;
    }
    if (!cmd) {
      toast("请输入要执行的命令");
      remoteRunCmd.focus();
      return;
    }
    if (state.remoteBusy) {
      return;
    }
    state.remoteBusy = true;
    remoteRunBtn.disabled = true;
    apiJson("/api/remote/run", {
      id: hostId,
      remote_dir: remoteDir,
      cmd: cmd
    }).then(function (data) {
      state.remoteBusy = false;
      remoteRunBtn.disabled = false;
      state.remoteRunSteps = Array.isArray(data.steps) ? data.steps : [];
      renderRemoteStepList(remoteRunSteps, state.remoteRunSteps, false);
      if (data.ok) {
        toast("命令执行完成");
      } else {
        toast(data.message || "命令执行失败");
      }
    }, function (err) {
      state.remoteBusy = false;
      remoteRunBtn.disabled = false;
      toast("执行失败：" + (err && err.message ? err.message : "网络错误"));
    });
  }



  // ---------- T17 代码地图 ----------

  function mapKindColor(kind) {
    if (kind === "function") { return "#7ff0ab"; }
    if (kind === "class") { return "#ffd23f"; }
    if (kind === "file") { return "#6fb3ff"; }
    if (kind === "module") { return "#c792ea"; }
    return "#9aa8a0";
  }

  function mapKindName(kind) {
    if (kind === "function") { return "函数"; }
    if (kind === "class") { return "类"; }
    if (kind === "file") { return "文件"; }
    if (kind === "module") { return "模块"; }
    return kind || "节点";
  }

  function mapEdgeName(kind) {
    if (kind === "calls") { return "调用"; }
    if (kind === "imports") { return "导入"; }
    if (kind === "defines") { return "定义"; }
    if (kind === "extends") { return "继承"; }
    return kind || "关系";
  }

  function mapNodeLocation(node) {
    if (!node) { return ""; }
    if (node.kind === "module" || !node.file) {
      return "外部模块 " + (node.name || "");
    }
    return node.file + ":" + (node.start_line || 0);
  }

  function mapGraph() {
    return state.map.graph;
  }

  function mapNodes() {
    var g = mapGraph();
    return g && Array.isArray(g.nodes) ? g.nodes : [];
  }

  function mapEdges() {
    var g = mapGraph();
    return g && Array.isArray(g.edges) ? g.edges : [];
  }

  function mapLayout() {
    var nodes = mapNodes();
    var edges = mapEdges();
    var groups = {};
    nodes.forEach(function (n) {
      var key = n.kind === "file" ? "__files__" : (n.file || ("__other_" + n.kind));
      if (!groups[key]) { groups[key] = []; }
      groups[key].push(n);
    });
    var keys = Object.keys(groups).sort();
    var cols = Math.max(1, Math.ceil(Math.sqrt(keys.length)));
    var cell = 230;
    keys.forEach(function (key, gi) {
      var gx = (gi % cols) * cell;
      var gy = Math.floor(gi / cols) * cell;
      var list = groups[key];
      var radius = Math.max(22, Math.min(78, 14 * Math.sqrt(list.length)));
      list.forEach(function (n, i) {
        var angle = (i / Math.max(1, list.length)) * Math.PI * 2;
        var r = list.length === 1 ? 0 : radius;
        n._x = gx + Math.cos(angle) * r;
        n._y = gy + Math.sin(angle) * r;
      });
    });
    var degree = {};
    edges.forEach(function (e) {
      degree[e.from] = (degree[e.from] || 0) + 1;
      degree[e.to] = (degree[e.to] || 0) + 1;
    });
    nodes.forEach(function (n) {
      var base = (n.kind === "file" || n.kind === "class") ? 8 : 6;
      n._r = Math.min(15, base + Math.sqrt(degree[n.id] || 0) * 1.3);
    });
    state.map.nodeById = {};
    nodes.forEach(function (n) { state.map.nodeById[n.id] = n; });
  }

  function mapResize() {
    if (!mapCanvas || !mapCanvasWrap) { return; }
    var w = mapCanvasWrap.clientWidth || 800;
    var h = mapCanvasWrap.clientHeight || 600;
    var dpr = window.devicePixelRatio || 1;
    mapCanvas.width = Math.max(1, Math.round(w * dpr));
    mapCanvas.height = Math.max(1, Math.round(h * dpr));
    mapDraw();
  }

  function mapToScreen(x, y) {
    var v = state.map.view;
    return [x * v.scale + v.tx, y * v.scale + v.ty];
  }

  function mapToWorld(sx, sy) {
    var v = state.map.view;
    return [(sx - v.tx) / v.scale, (sy - v.ty) / v.scale];
  }

  function mapDrawArrow(ctx, x1, y1, x2, y2, color, width) {
    var dx = x2 - x1;
    var dy = y2 - y1;
    var len = Math.sqrt(dx * dx + dy * dy) || 1;
    var ux = dx / len;
    var uy = dy / len;
    var size = Math.min(10, Math.max(5, width * 3.2));
    var ax = x2 - ux * size * 1.8;
    var ay = y2 - uy * size * 1.8;
    ctx.beginPath();
    ctx.moveTo(x1, y1);
    ctx.lineTo(ax, ay);
    ctx.strokeStyle = color;
    ctx.lineWidth = width;
    ctx.stroke();
    ctx.beginPath();
    ctx.moveTo(x2, y2);
    ctx.lineTo(x2 - ux * size - uy * size * 0.5, y2 - uy * size + ux * size * 0.5);
    ctx.lineTo(x2 - ux * size + uy * size * 0.5, y2 - uy * size - ux * size * 0.5);
    ctx.closePath();
    ctx.fillStyle = color;
    ctx.fill();
  }

  function mapDraw() {
    if (!mapCanvas) { return; }
    var ctx = mapCanvas.getContext("2d");
    if (!ctx) { return; }
    var dpr = window.devicePixelRatio || 1;
    var w = mapCanvas.width / dpr;
    var h = mapCanvas.height / dpr;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, w, h);
    var nodes = mapNodes();
    var byId = state.map.nodeById || {};
    var selectedId = state.map.selectedId;
    var matchIds = state.map.matchIds || {};
    var view = state.map.view;

    mapEdges().forEach(function (e) {
      var a = byId[e.from];
      var b = byId[e.to];
      if (!a || !b) { return; }
      var p1 = mapToScreen(a._x, a._y);
      var p2 = mapToScreen(b._x, b._y);
      var dx = p2[0] - p1[0];
      var dy = p2[1] - p1[1];
      var len = Math.sqrt(dx * dx + dy * dy) || 1;
      var x1 = p1[0] + (dx / len) * (a._r || 6) * view.scale;
      var y1 = p1[1] + (dy / len) * (a._r || 6) * view.scale;
      var x2 = p2[0] - (dx / len) * (b._r || 6) * view.scale;
      var y2 = p2[1] - (dy / len) * (b._r || 6) * view.scale;
      var hi = selectedId && (e.from === selectedId || e.to === selectedId);
      var col = e.kind === "calls" ? "rgba(127,240,171," : (e.kind === "imports" ? "rgba(111,179,255," : "rgba(160,175,168,");
      var alpha = hi ? "0.85)" : (selectedId ? "0.13)" : "0.34)");
      mapDrawArrow(ctx, x1, y1, x2, y2, col + alpha, hi ? 1.8 : 0.9);
    });

    nodes.forEach(function (n) {
      var p = mapToScreen(n._x, n._y);
      var r = Math.max(3, (n._r || 6) * view.scale);
      if (p[0] < -r || p[1] < -r || p[0] > w + r || p[1] > h + r) { return; }
      var color = mapKindColor(n.kind);
      if (matchIds[n.id]) {
        ctx.beginPath();
        ctx.arc(p[0], p[1], r + 5, 0, Math.PI * 2);
        ctx.fillStyle = "rgba(255,210,63,0.28)";
        ctx.fill();
        ctx.strokeStyle = "#ffd23f";
        ctx.lineWidth = 2;
        ctx.stroke();
      }
      if (n.id === selectedId) {
        ctx.beginPath();
        ctx.arc(p[0], p[1], r + 5, 0, Math.PI * 2);
        ctx.fillStyle = "rgba(127,240,171,0.22)";
        ctx.fill();
        ctx.strokeStyle = "#ffffff";
        ctx.lineWidth = 2;
        ctx.stroke();
      }
      ctx.beginPath();
      ctx.arc(p[0], p[1], r, 0, Math.PI * 2);
      ctx.fillStyle = color;
      ctx.fill();
      if (n.kind === "file") {
        ctx.strokeStyle = "#d9efff";
        ctx.lineWidth = 1;
        ctx.stroke();
      }
      var showLabel = view.scale >= 0.85 || n.id === selectedId || matchIds[n.id] || n.id === state.map.hoverId || n.kind === "file";
      if (showLabel && view.scale >= 0.45) {
        ctx.font = "11px sans-serif";
        ctx.fillStyle = n.id === selectedId ? "#ffffff" : "#cfdcd4";
        var label = n.qualname || n.name || "";
        if (label.length > 26) { label = label.slice(0, 25) + "…"; }
        ctx.fillText(label, p[0] + r + 4, p[1] + 4);
      }
    });
  }

  function mapHitTest(sx, sy) {
    var wpt = mapToWorld(sx, sy);
    var best = null;
    var bestDist = Infinity;
    mapNodes().forEach(function (n) {
      var dx = n._x - wpt[0];
      var dy = n._y - wpt[1];
      var d = dx * dx + dy * dy;
      var r = (n._r || 6) + 8 / state.map.view.scale;
      if (d <= r * r && d < bestDist) {
        best = n;
        bestDist = d;
      }
    });
    return best;
  }

  function mapRenderDetail(node) {
    if (!mapDetailBody) { return; }
    mapDetailBody.textContent = "";
    if (!node) {
      mapDetailBody.className = "map-detail-body map-detail-empty";
      mapDetailBody.textContent = "点击图上的节点，这里会显示文件:行号、被谁调用、调用了谁和证据等级。";
      return;
    }
    mapDetailBody.className = "map-detail-body";
    function add(tag, cls, text) {
      var el = document.createElement(tag);
      if (cls) { el.className = cls; }
      if (typeof text === "string") { el.textContent = text; }
      mapDetailBody.appendChild(el);
      return el;
    }
    add("div", "map-node-title", node.qualname || node.name || node.id);
    add("div", "map-node-row", "类型：" + mapKindName(node.kind) + "（" + node.kind + "）");
    var loc = mapNodeLocation(node);
    if (node.end_line) { loc += "（第 " + node.start_line + "–" + node.end_line + " 行）"; }
    add("div", "map-node-loc", loc);
    if (node.lang) { add("div", "map-node-row", "语言：" + node.lang); }

    var callers = [];
    var callees = [];
    var other = [];
    var evidence = {};
    mapEdges().forEach(function (e) {
      if (e.kind === "calls" && e.to === node.id) {
        var src = state.map.nodeById[e.from];
        if (src) { callers.push({ node: src, edge: e }); evidence[e.label] = true; }
      }
      if (e.kind === "calls" && e.from === node.id) {
        var dst = state.map.nodeById[e.to];
        if (dst) { callees.push({ node: dst, edge: e }); evidence[e.label] = true; }
      }
      if (e.kind !== "calls" && (e.from === node.id || e.to === node.id)) {
        other.push(e);
        evidence[e.label] = true;
      }
    });

    function addRelation(title, items) {
      add("div", "map-node-row", title + "（" + items.length + "）：");
      if (!items.length) {
        add("div", "map-node-row", "（暂无）");
        return;
      }
      var ul = add("ul", "map-node-list", "");
      items.slice(0, 40).forEach(function (it) {
        var li = document.createElement("li");
        var target = it.node;
        li.textContent = (target.qualname || target.name) + "（" + mapNodeLocation(target) +
          " · 第 " + it.edge.line + " 行）";
        var badge = document.createElement("span");
        badge.className = "map-badge " + it.edge.label;
        badge.textContent = it.edge.label;
        li.appendChild(badge);
        ul.appendChild(li);
      });
      if (items.length > 40) {
        add("div", "map-node-row", "……还有 " + (items.length - 40) + " 个");
      }
    }
    addRelation("被谁调用", callers);
    addRelation("调用了谁", callees);
    if (other.length) {
      add("div", "map-node-row", "其他关系（" + other.length + "）：");
      var ul2 = add("ul", "map-node-list", "");
      other.slice(0, 30).forEach(function (e) {
        var peer = state.map.nodeById[e.from === node.id ? e.to : e.from];
        var dir = e.from === node.id ? "→" : "←";
        var li = document.createElement("li");
        li.textContent = mapEdgeName(e.kind) + " " + dir + " " +
          (peer ? (peer.qualname || peer.name) : e.to) + "（第 " + e.line + " 行）";
        var badge = document.createElement("span");
        badge.className = "map-badge " + e.label;
        badge.textContent = e.label;
        li.appendChild(badge);
        ul2.appendChild(li);
      });
    }
    var evKeys = Object.keys(evidence);
    if (evKeys.length) {
      add("div", "map-node-row", "证据等级：" + evKeys.join(" / "));
    }
  }

  function mapSelectNode(node, center) {
    state.map.selectedId = node ? node.id : null;
    mapRenderDetail(node);
    if (node && center) {
      var w = mapCanvasWrap.clientWidth || 800;
      var h = mapCanvasWrap.clientHeight || 600;
      state.map.view.tx = w / 2 - node._x * state.map.view.scale;
      state.map.view.ty = h / 2 - node._y * state.map.view.scale;
    }
    mapDraw();
  }

  function mapShowHint(text) {
    if (!mapHint) { return; }
    if (text) {
      mapHint.textContent = text;
      mapHint.hidden = false;
    } else {
      mapHint.textContent = "";
      mapHint.hidden = true;
    }
  }

  function mapRenderSummary(extra) {
    if (!mapSummary) { return; }
    var g = mapGraph();
    if (!g) {
      mapSummary.textContent = "还没有加载地图";
      return;
    }
    var s = g.summary || {};
    var nodes = mapNodes().length;
    var edges = mapEdges().length;
    var parts = [
      "文件 " + (s.files || 0),
      "函数 " + (s.functions || 0),
      "节点 " + nodes,
      "边 " + edges,
      g.treesitter ? "tree-sitter" : "正则解析"
    ];
    if (extra) { parts.unshift(extra); }
    mapSummary.textContent = parts.join(" · ");
  }

  function mapLoadMap(id) {
    if (!id) { return Promise.resolve(); }
    return api("/api/map?id=" + encodeURIComponent(id)).then(function (data) {
      if (!data || (!data.nodes && !(data.graph && data.graph.nodes))) {
        throw new Error(data && data.message ? data.message : "地图数据为空");
      }
      var graph = {
        nodes: data.nodes || (data.graph && data.graph.nodes) || [],
        edges: data.edges || (data.graph && data.graph.edges) || [],
        summary: data.summary || {},
        project_dir: data.project_dir || "",
        project_name: data.project_name || "",
        built_at: data.built_at || "",
        hint: data.hint || "",
        treesitter: !!data.treesitter
      };
      state.map.graph = graph;
      state.map.mapId = data.map_id || data.id || id;
      state.map.selectedId = null;
      state.map.matchIds = {};
      state.map.hoverId = null;
      state.map.view = { scale: 1, tx: 60, ty: 60 };
      mapLayout();
      if (mapEmpty) { mapEmpty.hidden = true; }
      mapRenderSummary();
      mapShowHint(graph.hint);
      mapRenderDetail(null);
      if (mapSelect) { mapSelect.value = state.map.mapId; }
      window.setTimeout(mapResize, 0);
      mapResize();
      return data;
    });
  }

  function mapLoadList(selectId) {
    return api("/api/map/list").then(function (data) {
      var maps = Array.isArray(data.maps) ? data.maps : (Array.isArray(data.items) ? data.items : []);
      state.map.maps = maps;
      state.map.listLoaded = true;
      if (mapSelect) {
        mapSelect.textContent = "";
        var opt0 = document.createElement("option");
        opt0.value = "";
        opt0.textContent = maps.length ? "（选择已有地图）" : "（还没有）";
        mapSelect.appendChild(opt0);
        maps.forEach(function (m) {
          var opt = document.createElement("option");
          opt.value = m.id;
          var label = (m.project_name || m.dir || m.id) + "（" +
            (m.files || 0) + " 文件 / " + (m.nodes || 0) + " 节点）";
          opt.textContent = label;
          mapSelect.appendChild(opt);
        });
        if (selectId) {
          mapSelect.value = selectId;
        } else if (state.map.mapId) {
          mapSelect.value = state.map.mapId;
        }
      }
      if (!state.map.graph && maps.length) {
        return mapLoadMap(selectId || maps[0].id);
      }
      if (selectId && selectId !== state.map.mapId) {
        return mapLoadMap(selectId);
      }
      return null;
    }).catch(function (err) {
      if (mapProgressText) {
        mapProgressText.textContent = "读取地图列表失败：" + (err && err.message ? err.message : "网络错误");
      }
    });
  }

  function mapPollBuild(buildId) {
    if (state.map.pollTimer) {
      window.clearTimeout(state.map.pollTimer);
      state.map.pollTimer = null;
    }
    api("/api/map?id=" + encodeURIComponent(buildId)).then(function (data) {
      var percent = typeof data.progress === "number" ? data.progress : 0;
      if (mapProgress) { mapProgress.hidden = false; }
      if (mapProgressBar) { mapProgressBar.style.width = Math.max(0, Math.min(100, percent)) + "%"; }
      if (mapProgressText) { mapProgressText.textContent = data.message || "正在生成地图…"; }
      if (data.status === "done") {
        state.map.building = false;
        if (mapBuildBtn) { mapBuildBtn.disabled = false; }
        if (mapProgressBar) { mapProgressBar.style.width = "100%"; }
        var res = data.result || {};
        if (mapProgressText) {
          mapProgressText.textContent = data.message || "地图生成完成";
        }
        var hint = res.hint || "";
        if (hint) { mapShowHint(hint); }
        var mapId = data.map_id || res.map_id || "";
        var msg = res.message || "地图已生成";
        toast("地图已生成：" + msg);
        mapLoadList(mapId).then(function () {
          if (mapId) { return mapLoadMap(mapId); }
          return null;
        }).catch(function (err) {
          toast("加载地图失败：" + (err && err.message ? err.message : "网络错误"));
        });
        return;
      }
      if (data.status === "failed") {
        state.map.building = false;
        if (mapBuildBtn) { mapBuildBtn.disabled = false; }
        var errMsg = data.message || "地图生成失败";
        if (mapProgressText) { mapProgressText.textContent = errMsg; }
        toast(errMsg);
        return;
      }
      state.map.pollTimer = window.setTimeout(function () { mapPollBuild(buildId); }, 350);
    }).catch(function (err) {
      if (mapProgressText) {
        mapProgressText.textContent = "查询进度失败：" + (err && err.message ? err.message : "网络错误");
      }
      state.map.pollTimer = window.setTimeout(function () { mapPollBuild(buildId); }, 800);
    });
  }

  function mapStartBuild() {
    if (state.map.building) { return; }
    var dir = mapDirInput ? mapDirInput.value.trim() : "";
    if (!dir) {
      toast("请填写项目目录");
      if (mapDirInput) { mapDirInput.focus(); }
      return;
    }
    state.map.building = true;
    if (mapBuildBtn) { mapBuildBtn.disabled = true; }
    if (mapProgress) { mapProgress.hidden = false; }
    if (mapProgressBar) { mapProgressBar.style.width = "4%"; }
    if (mapProgressText) { mapProgressText.textContent = "正在提交生成任务…"; }
    apiJson("/api/map/build", "POST", { dir: dir }).then(function (data) {
      var buildId = data.build_id || data.id;
      if (!buildId) {
        throw new Error(data.message || "后端没有返回 build 编号");
      }
      if (mapProgressText) { mapProgressText.textContent = data.message || "已开始生成地图…"; }
      mapPollBuild(buildId);
    }).catch(function (err) {
      state.map.building = false;
      if (mapBuildBtn) { mapBuildBtn.disabled = false; }
      var msg = "生成失败：" + (err && err.message ? err.message : "网络错误");
      if (mapProgressText) { mapProgressText.textContent = msg; }
      toast(msg);
    });
  }

  function mapLocalSearch(q) {
    var keyword = (q || "").trim().toLowerCase();
    var matches = [];
    mapNodes().forEach(function (n) {
      var hay = [n.name, n.qualname, n.file, n.id].filter(Boolean).join(" ").toLowerCase();
      if (keyword && hay.indexOf(keyword) !== -1) {
        matches.push({ id: n.id, name: n.name, qualname: n.qualname, file: n.file, line: n.start_line, kind_raw: n.kind });
      }
    });
    return matches;
  }

  function mapApplySearch(q, matches) {
    state.map.matchIds = {};
    var firstNode = null;
    (matches || []).forEach(function (m) {
      if (!m || !m.id) { return; }
      state.map.matchIds[m.id] = true;
      if (!firstNode && state.map.nodeById[m.id]) {
        firstNode = state.map.nodeById[m.id];
      }
    });
    var count = Object.keys(state.map.matchIds).length;
    if (firstNode) {
      mapSelectNode(firstNode, true);
    } else {
      mapDraw();
    }
    mapRenderSummary("搜索「" + q + "」：" + count + " 个匹配");
  }

  function mapRunSearch() {
    var q = mapSearchInput ? mapSearchInput.value.trim() : "";
    if (!q) {
      state.map.matchIds = {};
      mapDraw();
      mapRenderSummary();
      return;
    }
    if (!state.map.mapId) {
      toast("还没有加载地图");
      return;
    }
    api("/api/map/search?q=" + encodeURIComponent(q) + "&id=" + encodeURIComponent(state.map.mapId))
      .then(function (data) {
        var matches = Array.isArray(data.matches) ? data.matches : [];
        mapApplySearch(q, matches);
        if (!matches.length) {
          toast("没有找到匹配「" + q + "」的符号或文件");
        }
      })
      .catch(function (err) {
        var local = mapLocalSearch(q);
        mapApplySearch(q, local);
        toast("搜索接口出错，已在本地搜索：" + (err && err.message ? err.message : "网络错误"));
      });
  }

  function mapShowReport() {
    if (!state.map.mapId) {
      toast("还没有加载地图");
      return;
    }
    var url = "/api/map/report?id=" + encodeURIComponent(state.map.mapId);
    if (typeof window.fetch !== "function") {
      toast("当前浏览器不支持打开报告");
      return;
    }
    window.fetch(url).then(function (res) {
      return res.text().then(function (text) {
        if (!res.ok) {
          var msg = "读取报告失败（" + res.status + "）";
          try {
            var parsed = JSON.parse(text);
            if (parsed && parsed.error) { msg = parsed.error; }
          } catch (e) { /* 保留通用中文提示 */ }
          throw new Error(msg);
        }
        return text;
      });
    }).then(function (text) {
      if (mapReportText) { mapReportText.textContent = text; }
      if (mapReportModal) { mapReportModal.hidden = false; }
    }).catch(function (err) {
      toast(err && err.message ? err.message : "打开报告失败");
    });
  }

  function mapBindEvents() {
    if (mapBuildBtn) {
      mapBuildBtn.addEventListener("click", mapStartBuild);
    }
    if (mapDirInput) {
      mapDirInput.addEventListener("keydown", function (event) {
        if (event.key === "Enter") {
          event.preventDefault();
          mapStartBuild();
        }
      });
    }
    if (mapSelect) {
      mapSelect.addEventListener("change", function () {
        if (!mapSelect.value) { return; }
        mapLoadMap(mapSelect.value).catch(function (err) {
          toast("加载地图失败：" + (err && err.message ? err.message : "网络错误"));
        });
      });
    }
    if (mapSearchInput) {
      mapSearchInput.addEventListener("keydown", function (event) {
        if (event.key === "Enter") {
          event.preventDefault();
          mapRunSearch();
        }
      });
      mapSearchInput.addEventListener("input", function () {
        if (!mapSearchInput.value.trim()) {
          state.map.matchIds = {};
          mapRenderSummary();
          mapDraw();
        }
      });
    }
    if (mapReportBtn) {
      mapReportBtn.addEventListener("click", mapShowReport);
    }
    if (mapBackBtn) {
      mapBackBtn.addEventListener("click", function () { setView("chat"); });
    }
    if (mapReportCloseBtn) {
      mapReportCloseBtn.addEventListener("click", function () {
        if (mapReportModal) { mapReportModal.hidden = true; }
      });
    }
    if (mapReportModal) {
      mapReportModal.addEventListener("click", function (event) {
        if (event.target === mapReportModal) { mapReportModal.hidden = true; }
      });
    }
    if (mapCanvas) {
      mapCanvas.addEventListener("wheel", function (event) {
        event.preventDefault();
        if (!state.map.graph) { return; }
        var rect = mapCanvas.getBoundingClientRect();
        var sx = event.clientX - rect.left;
        var sy = event.clientY - rect.top;
        var before = mapToWorld(sx, sy);
        var factor = event.deltaY < 0 ? 1.12 : 0.89;
        state.map.view.scale = Math.max(0.15, Math.min(4.5, state.map.view.scale * factor));
        state.map.view.tx = sx - before[0] * state.map.view.scale;
        state.map.view.ty = sy - before[1] * state.map.view.scale;
        mapDraw();
      }, { passive: false });

      mapCanvas.addEventListener("mousedown", function (event) {
        if (!state.map.graph) { return; }
        state.map.dragging = true;
        state.map.dragMoved = false;
        state.map.lastX = event.clientX;
        state.map.lastY = event.clientY;
        mapCanvas.classList.add("is-dragging");
      });

      window.addEventListener("mousemove", function (event) {
        if (!state.map.graph) { return; }
        if (!state.map.dragging) {
          var rect = mapCanvas.getBoundingClientRect();
          var ox = event.clientX - rect.left;
          var oy = event.clientY - rect.top;
          if (ox >= 0 && oy >= 0 && ox <= rect.width && oy <= rect.height) {
            var hit = mapHitTest(ox, oy);
            var hid = hit ? hit.id : null;
            if (hid !== state.map.hoverId) {
              state.map.hoverId = hid;
              mapDraw();
            }
          }
          return;
        }
        var dx = event.clientX - state.map.lastX;
        var dy = event.clientY - state.map.lastY;
        if (Math.abs(dx) + Math.abs(dy) > 2) { state.map.dragMoved = true; }
        state.map.view.tx += dx;
        state.map.view.ty += dy;
        state.map.lastX = event.clientX;
        state.map.lastY = event.clientY;
        mapDraw();
      });

      window.addEventListener("mouseup", function (event) {
        if (!state.map.dragging) { return; }
        state.map.dragging = false;
        mapCanvas.classList.remove("is-dragging");
        if (!state.map.dragMoved) {
          var rect = mapCanvas.getBoundingClientRect();
          var ox = event.clientX - rect.left;
          var oy = event.clientY - rect.top;
          var node = mapHitTest(ox, oy);
          mapSelectNode(node, false);
        }
      });
    }
    window.addEventListener("resize", function () {
      if (state.view === "map") { mapResize(); }
    });
  }

  // ---------- T18 自动化 ----------

  function formatFullTime(ms) {
    if (!ms) {
      return "";
    }
    var d = new Date(ms);
    if (isNaN(d.getTime())) {
      return "";
    }
    return d.getFullYear() + "-" + pad2(d.getMonth() + 1) + "-" + pad2(d.getDate()) +
      " " + pad2(d.getHours()) + ":" + pad2(d.getMinutes());
  }

  function autoTriggerName(trigger) {
    if (trigger === "file_change") { return "目录变动"; }
    if (trigger === "task_done") { return "任务完成"; }
    if (trigger === "task_failed") { return "任务失败"; }
    if (trigger === "webhook") { return "Webhook"; }
    return "定时";
  }

  function renderAutomationJobs() {
    if (!autoJobList) { return; }
    autoJobList.textContent = "";
    var jobs = state.automation.jobs || [];
    if (!jobs.length) {
      autoJobList.appendChild(makeEl("div", "auto-empty", "还没有自动化任务，点右上角「＋ 新建」添加一个。"));
      return;
    }
    jobs.forEach(function (job) {
      var card = makeEl("div", "auto-job" + (job.enabled ? "" : " is-disabled"));
      var top = makeEl("div", "auto-job-top");
      top.appendChild(makeEl("span", "auto-job-name", job.name || "未命名"));
      var trig = job.trigger_type === "event" ? (job.event_type || "") : "schedule";
      top.appendChild(makeEl("span", "auto-pill", autoTriggerName(trig)));
      if (job.last_status) {
        var pillCls = "auto-pill";
        if (job.last_status === "failed") { pillCls += " is-failed"; }
        if (job.last_status === "missed") { pillCls += " is-missed"; }
        top.appendChild(makeEl("span", pillCls, job.status_label || job.last_status));
      }
      card.appendChild(top);

      var meta = [];
      if (job.trigger_type === "event") {
        if (job.event_type === "file_change") {
          var exts = (job.extensions || []).join(" ");
          meta.push("监控：" + (job.watch_dir || job.project_dir || "未填目录") + (exts ? "（" + exts + "）" : ""));
        } else if (job.project_dir) {
          meta.push("项目：" + job.project_dir);
        } else {
          meta.push("范围：全局");
        }
      } else {
        meta.push("规则：" + (job.rule || ""));
        meta.push("下次运行：" + (job.next_run_text || "待计算"));
        if (job.project_dir) { meta.push("项目：" + job.project_dir); }
      }
      meta.push("上次运行：" + (job.last_run_text || "还没运行过"));
      card.appendChild(makeEl("div", "auto-job-meta", meta.join(" · ")));
      if (job.last_result) {
        card.appendChild(makeEl("div", "auto-job-result", "上次结果：" + job.last_result));
      }
      if (job.trigger_type === "event" && job.event_type === "webhook" && job.hook_token) {
        card.appendChild(makeEl(
          "div",
          "auto-job-token",
          "POST /api/hooks/" + job.id + "  令牌：" + job.hook_token
        ));
      }

      var actions = makeEl("div", "auto-job-actions");
      var toggleLabel = makeEl("label", "auto-job-toggle");
      var toggle = makeEl("input");
      toggle.type = "checkbox";
      toggle.checked = !!job.enabled;
      toggle.addEventListener("change", function () {
        apiJson("/api/automation/jobs/toggle", "POST", { id: job.id, enabled: toggle.checked })
          .then(function () {
            toast(toggle.checked ? "已启用" : "已停用");
            loadAutomationJobs();
          })
          .catch(function (err) {
            toggle.checked = !toggle.checked;
            toast("切换失败：" + (err && err.message ? err.message : "网络错误"));
          });
      });
      toggleLabel.appendChild(toggle);
      toggleLabel.appendChild(makeEl("span", "", "启用"));
      actions.appendChild(toggleLabel);

      var runBtn = makeEl("button", "task-btn primary", "立即运行");
      runBtn.type = "button";
      runBtn.addEventListener("click", function () { runAutomationJob(job, runBtn); });
      actions.appendChild(runBtn);

      var editBtn = makeEl("button", "task-btn", "编辑");
      editBtn.type = "button";
      editBtn.addEventListener("click", function () { editAutomationJob(job); });
      actions.appendChild(editBtn);

      var delBtn = makeEl("button", "task-btn danger", "删除");
      delBtn.type = "button";
      delBtn.addEventListener("click", function () {
        if (!window.confirm("确定删除自动化任务「" + (job.name || "") + "」吗？")) {
          return;
        }
        api("/api/automation/jobs?id=" + encodeURIComponent(job.id), { method: "DELETE" })
          .then(function () {
            toast("已删除");
            loadAutomationJobs();
          })
          .catch(function (err) {
            toast("删除失败：" + (err && err.message ? err.message : "网络错误"));
          });
      });
      actions.appendChild(delBtn);
      card.appendChild(actions);
      autoJobList.appendChild(card);
    });
  }

  function loadAutomationJobs() {
    return api("/api/automation/jobs")
      .then(function (data) {
        state.automation.jobs = data.jobs || [];
        renderAutomationJobs();
      })
      .catch(function (err) {
        toast("加载自动化任务失败：" + (err && err.message ? err.message : "网络错误"));
      });
  }

  function runAutomationJob(job, btn) {
    if (btn) { btn.disabled = true; }
    apiJson("/api/automation/run", "POST", { id: job.id })
      .then(function (data) {
        toast("已派发任务：" + (data.task_id || ""));
        loadAutomationJobs();
      })
      .catch(function (err) {
        toast("运行失败：" + (err && err.message ? err.message : "网络错误"));
      })
      .then(function () {
        if (btn) { btn.disabled = false; }
      });
  }

  function syncJobFormFields() {
    var trig = autoJobTrigger.value;
    var isSchedule = trig === "schedule";
    var showWatch = trig === "file_change";
    var showToken = trig === "webhook";
    autoJobRuleField.hidden = !isSchedule;
    autoRulePreview.hidden = !isSchedule;
    autoJobEventFields.hidden = !(showWatch || showToken);
    autoWatchField.hidden = !showWatch;
    autoExtField.hidden = !showWatch;
    autoDebounceField.hidden = !showWatch;
    autoTokenField.hidden = !showToken;
    if (!isSchedule) {
      autoRulePreview.classList.remove("is-error");
      autoRulePreview.textContent = "输入规则后这里显示接下来 5 次运行时间";
    }
  }

  function resetJobForm() {
    autoJobForm.reset();
    autoJobId.value = "";
    autoJobCli.value = "claude";
    autoJobVoice.value = "normal";
    autoJobTrigger.value = "schedule";
    autoJobMemory.checked = true;
    autoJobEnabled.checked = true;
    autoJobExt.value = "";
    autoJobDebounce.value = "2";
    autoJobToken.value = "";
    autoRulePreview.textContent = "输入规则后这里显示接下来 5 次运行时间";
    autoRulePreview.classList.remove("is-error");
    syncJobFormFields();
  }

  function editAutomationJob(job) {
    autoJobForm.hidden = false;
    autoJobId.value = job.id || "";
    autoJobName.value = job.name || "";
    autoJobDir.value = job.project_dir || "";
    autoJobPrompt.value = job.prompt || "";
    autoJobCli.value = job.cli || "claude";
    autoJobVoice.value = job.voice_level || "normal";
    var trig = job.trigger_type === "event" ? (job.event_type || "file_change") : "schedule";
    autoJobTrigger.value = trig;
    autoJobRule.value = job.rule || "";
    autoJobWatchDir.value = job.watch_dir || "";
    autoJobExt.value = (job.extensions || []).join(",");
    autoJobDebounce.value = job.debounce_seconds != null ? String(job.debounce_seconds) : "2";
    autoJobToken.value = job.hook_token || "";
    autoJobMemory.checked = !!job.use_memory;
    autoJobEnabled.checked = !!job.enabled;
    syncJobFormFields();
    if (trig === "schedule" && autoJobRule.value.trim()) {
      previewCronRule(autoJobRule.value);
    }
    autoJobForm.scrollIntoView({ block: "nearest" });
  }

  function previewCronRule(rule) {
    if (state.automation.ruleTimer) {
      window.clearTimeout(state.automation.ruleTimer);
      state.automation.ruleTimer = null;
    }
    var seq = ++state.automation.ruleSeq;
    if (!rule || !rule.trim()) {
      autoRulePreview.classList.remove("is-error");
      autoRulePreview.textContent = "输入规则后这里显示接下来 5 次运行时间";
      return;
    }
    apiJson("/api/automation/test-cron", "POST", { rule: rule.trim() })
      .then(function (data) {
        if (seq !== state.automation.ruleSeq) { return; }
        autoRulePreview.classList.remove("is-error");
        var lines = ["接下来 5 次运行时间："];
        (data.next_runs || []).forEach(function (t) { lines.push(t); });
        autoRulePreview.textContent = lines.join("\n");
      })
      .catch(function (err) {
        if (seq !== state.automation.ruleSeq) { return; }
        autoRulePreview.classList.add("is-error");
        autoRulePreview.textContent = err && err.message ? err.message : "规则不对";
      });
  }

  function submitJobForm(event) {
    event.preventDefault();
    var trig = autoJobTrigger.value;
    var payload = {
      name: autoJobName.value.trim(),
      project_dir: autoJobDir.value.trim(),
      prompt: autoJobPrompt.value.trim(),
      cli: autoJobCli.value.trim() || "claude",
      voice_level: autoJobVoice.value,
      use_memory: autoJobMemory.checked,
      enabled: autoJobEnabled.checked
    };
    if (autoJobId.value.trim()) {
      payload.id = autoJobId.value.trim();
    }
    if (trig === "schedule") {
      payload.trigger_type = "schedule";
      payload.rule = autoJobRule.value.trim();
    } else if (trig === "file_change") {
      payload.trigger_type = "event";
      payload.event_type = "file_change";
      payload.watch_dir = autoJobWatchDir.value.trim();
      payload.extensions = autoJobExt.value.trim();
      payload.debounce_seconds = Number(autoJobDebounce.value || 0);
    } else if (trig === "webhook") {
      payload.trigger_type = "webhook";
      payload.hook_token = autoJobToken.value.trim();
    } else {
      payload.trigger_type = "event";
      payload.event_type = trig;
    }
    apiJson("/api/automation/jobs", "POST", payload)
      .then(function () {
        autoJobForm.hidden = true;
        resetJobForm();
        toast("已保存自动化任务");
        loadAutomationJobs();
      })
      .catch(function (err) {
        toast("保存失败：" + (err && err.message ? err.message : "网络错误"));
      });
  }

  function renderTemplates() {
    if (!tplList) { return; }
    tplList.textContent = "";
    var templates = state.automation.templates || [];
    if (!templates.length) {
      tplList.appendChild(makeEl("div", "auto-empty", "还没有任务模板。"));
      return;
    }
    templates.forEach(function (tpl) {
      var card = makeEl("div", "tpl-card");
      card.dataset.templateId = tpl.id || "";
      if (state.automation.selectedTemplateId === tpl.id) {
        card.classList.add("is-selected");
      }
      card.addEventListener("click", function (event) {
        if (event.target && event.target.closest && event.target.closest("button")) {
          return;
        }
        state.automation.selectedTemplateId = tpl.id || "";
        renderTemplates();
      });
      var top = makeEl("div", "tpl-card-top");
      top.appendChild(makeEl("span", "tpl-card-name", tpl.name || "未命名模板"));
      top.appendChild(makeEl(
        "span",
        "auto-pill" + (tpl.enabled ? " is-on" : " is-off"),
        tpl.enabled ? "启用" : "停用"
      ));
      top.appendChild(makeEl("span", "auto-pill", "已跑 " + (Number(tpl.run_count) || 0) + " 次"));
      card.appendChild(top);
      if (tpl.description) {
        card.appendChild(makeEl("div", "tpl-card-desc", tpl.description));
      }
      var meta = [];
      if (tpl.project_dir) { meta.push("项目：" + tpl.project_dir); }
      meta.push("CLI：" + (tpl.cli || "claude"));
      meta.push("档位：" + (tpl.voice_level_name || tpl.voice_level || "正常"));
      meta.push(tpl.use_memory ? "带记忆文件" : "不带记忆文件");
      card.appendChild(makeEl("div", "auto-job-meta", meta.join(" · ")));
      if (tpl.prompt) {
        card.appendChild(makeEl("div", "tpl-card-desc", tpl.prompt));
      }
      var actions = makeEl("div", "tpl-card-actions");
      var runBtn = makeEl("button", "task-btn primary", "一键起任务");
      runBtn.type = "button";
      runBtn.addEventListener("click", function () { runTemplate(tpl, runBtn); });
      actions.appendChild(runBtn);
      var editBtn = makeEl("button", "task-btn", "编辑");
      editBtn.type = "button";
      editBtn.addEventListener("click", function () { editTemplate(tpl); });
      actions.appendChild(editBtn);
      var delBtn = makeEl("button", "task-btn danger", "删除");
      delBtn.type = "button";
      delBtn.addEventListener("click", function () {
        if (!window.confirm("确定删除模板「" + (tpl.name || "") + "」吗？")) {
          return;
        }
        api("/api/templates?id=" + encodeURIComponent(tpl.id), { method: "DELETE" })
          .then(function () {
            toast("已删除模板");
            loadTemplates();
          })
          .catch(function (err) {
            toast("删除失败：" + (err && err.message ? err.message : "网络错误"));
          });
      });
      actions.appendChild(delBtn);
      card.appendChild(actions);
      tplList.appendChild(card);
    });
  }

  function loadTemplates() {
    return api("/api/templates")
      .then(function (data) {
        state.automation.templates = data.templates || [];
        var list = state.automation.templates;
        var exists = false;
        for (var i = 0; i < list.length; i += 1) {
          if (list[i].id === state.automation.selectedTemplateId) {
            exists = true;
            break;
          }
        }
        if (!exists) {
          state.automation.selectedTemplateId = "";
          for (var j = 0; j < list.length; j += 1) {
            if (list[j].enabled) {
              state.automation.selectedTemplateId = list[j].id;
              break;
            }
          }
          if (!state.automation.selectedTemplateId && list.length) {
            state.automation.selectedTemplateId = list[0].id;
          }
        }
        renderTemplates();
      })
      .catch(function (err) {
        toast("加载模板失败：" + (err && err.message ? err.message : "网络错误"));
      });
  }

  function runTemplate(tpl, btn) {
    if (btn) { btn.disabled = true; }
    state.automation.selectedTemplateId = tpl.id || "";
    apiJson("/api/templates/run", "POST", { id: tpl.id })
      .then(function (data) {
        toast("已从模板起任务：" + (data.task_id || ""));
        loadTemplates();
      })
      .catch(function (err) {
        toast("起任务失败：" + (err && err.message ? err.message : "网络错误"));
      })
      .then(function () {
        if (btn) { btn.disabled = false; }
      });
  }

  function resetTemplateForm() {
    tplForm.reset();
    tplId.value = "";
    tplCli.value = "claude";
    tplVoice.value = "normal";
    tplMemory.checked = true;
    tplEnabled.checked = true;
  }

  function editTemplate(tpl) {
    tplForm.hidden = false;
    tplId.value = tpl.id || "";
    tplName.value = tpl.name || "";
    tplDesc.value = tpl.description || "";
    tplDir.value = tpl.project_dir || "";
    tplPrompt.value = tpl.prompt || "";
    tplCli.value = tpl.cli || "claude";
    tplVoice.value = tpl.voice_level || "normal";
    tplMemory.checked = !!tpl.use_memory;
    tplEnabled.checked = !!tpl.enabled;
    tplForm.scrollIntoView({ block: "nearest" });
  }

  function submitTemplateForm(event) {
    event.preventDefault();
    var payload = {
      name: tplName.value.trim(),
      description: tplDesc.value.trim(),
      project_dir: tplDir.value.trim(),
      prompt: tplPrompt.value.trim(),
      cli: tplCli.value.trim() || "claude",
      voice_level: tplVoice.value,
      use_memory: tplMemory.checked,
      enabled: tplEnabled.checked
    };
    if (tplId.value.trim()) {
      payload.id = tplId.value.trim();
    }
    apiJson("/api/templates", "POST", payload)
      .then(function () {
        tplForm.hidden = true;
        resetTemplateForm();
        toast("已保存模板");
        loadTemplates();
      })
      .catch(function (err) {
        toast("保存失败：" + (err && err.message ? err.message : "网络错误"));
      });
  }

  function syncMemoryScopeUI() {
    var isProject = state.automation.memoryScope === "project";
    memoryProjectField.hidden = !isProject;
    memoryScopeGlobal.classList.toggle("is-active", !isProject);
    memoryScopeProject.classList.toggle("is-active", isProject);
  }

  function loadMemory() {
    var scope = state.automation.memoryScope;
    var dir = memoryProjectDir ? memoryProjectDir.value.trim() : "";
    state.automation.memoryProjectDir = dir;
    if (scope === "project" && !dir) {
      state.automation.memoryInfo = null;
      memoryText.value = "";
      memoryUpdated.textContent = "先填项目目录";
      return Promise.resolve();
    }
    var url = "/api/memory?scope=" + encodeURIComponent(scope);
    if (scope === "project") {
      url += "&project_dir=" + encodeURIComponent(dir);
    }
    return api(url)
      .then(function (data) {
        state.automation.memoryInfo = data;
        memoryText.value = data.text || "";
        memoryUpdated.textContent = data.updated_text || "还没保存过";
      })
      .catch(function (err) {
        toast("读取记忆失败：" + (err && err.message ? err.message : "网络错误"));
      });
  }

  function saveMemory(clear) {
    var scope = state.automation.memoryScope;
    var dir = memoryProjectDir ? memoryProjectDir.value.trim() : "";
    state.automation.memoryProjectDir = dir;
    if (scope === "project" && !dir) {
      toast("先填项目目录");
      return;
    }
    if (clear && !window.confirm("确定清空这份记忆文件吗？")) {
      return;
    }
    apiJson("/api/memory", "POST", {
      scope: scope,
      project_dir: dir,
      text: clear ? "" : memoryText.value
    })
      .then(function (data) {
        state.automation.memoryInfo = data;
        memoryText.value = data.text || "";
        memoryUpdated.textContent = data.updated_text || "还没保存过";
        toast(clear ? "已清空记忆文件" : "已保存记忆文件");
      })
      .catch(function (err) {
        toast("保存失败：" + (err && err.message ? err.message : "网络错误"));
      });
  }

  function loadAutomation() {
    syncMemoryScopeUI();
    loadAutomationJobs();
    loadTemplates();
    loadMemory();
  }

  function automationBindEvents() {
    if (automationOpenBtn) {
      automationOpenBtn.addEventListener("click", function () {
        setView(state.view === "automation" ? "chat" : "automation");
      });
    }
    if (automationBackBtn) {
      automationBackBtn.addEventListener("click", function () { setView("chat"); });
    }
    if (autoNewJobBtn) {
      autoNewJobBtn.addEventListener("click", function () {
        resetJobForm();
        autoJobForm.hidden = false;
        autoJobName.focus();
      });
    }
    if (autoJobCancelBtn) {
      autoJobCancelBtn.addEventListener("click", function () {
        autoJobForm.hidden = true;
        resetJobForm();
      });
    }
    if (autoJobForm) {
      autoJobForm.addEventListener("submit", submitJobForm);
    }
    if (autoJobTrigger) {
      autoJobTrigger.addEventListener("change", function () {
        syncJobFormFields();
        if (autoJobTrigger.value === "schedule" && autoJobRule.value.trim()) {
          previewCronRule(autoJobRule.value);
        }
      });
    }
    if (autoJobRule) {
      autoJobRule.addEventListener("input", function () {
        if (state.automation.ruleTimer) {
          window.clearTimeout(state.automation.ruleTimer);
        }
        state.automation.ruleTimer = window.setTimeout(function () {
          previewCronRule(autoJobRule.value);
        }, 260);
      });
    }
    if (tplNewBtn) {
      tplNewBtn.addEventListener("click", function () {
        resetTemplateForm();
        tplForm.hidden = false;
        tplName.focus();
      });
    }
    if (tplCancelBtn) {
      tplCancelBtn.addEventListener("click", function () {
        tplForm.hidden = true;
        resetTemplateForm();
      });
    }
    if (tplForm) {
      tplForm.addEventListener("submit", submitTemplateForm);
    }
    if (memoryScopeGlobal) {
      memoryScopeGlobal.addEventListener("click", function () {
        state.automation.memoryScope = "global";
        syncMemoryScopeUI();
        loadMemory();
      });
    }
    if (memoryScopeProject) {
      memoryScopeProject.addEventListener("click", function () {
        state.automation.memoryScope = "project";
        syncMemoryScopeUI();
        loadMemory();
      });
    }
    if (memoryProjectDir) {
      memoryProjectDir.addEventListener("change", function () {
        state.automation.memoryProjectDir = memoryProjectDir.value.trim();
        loadMemory();
      });
    }
    if (memorySaveBtn) {
      memorySaveBtn.addEventListener("click", function () { saveMemory(false); });
    }
    if (memoryClearBtn) {
      memoryClearBtn.addEventListener("click", function () { saveMemory(true); });
    }
    if (memoryReloadBtn) {
      memoryReloadBtn.addEventListener("click", function () { loadMemory(); });
    }
  }

  // ---------- T19a 工作区（文件树 + 预览） ----------

  function filesSessionQuery() {
    if (!state.activeId) {
      return "";
    }
    return "&session_id=" + encodeURIComponent(state.activeId);
  }

  function filesRawUrl(path) {
    return "/api/files/raw?path=" + encodeURIComponent(path) + filesSessionQuery();
  }

  function filesKindLabel(kind) {
    var labels = { text: "文本", markdown: "Markdown", image: "图片", pdf: "PDF", other: "其他" };
    return labels[kind] || "文件";
  }

  function filesLanguage(name) {
    var lower = String(name || "").toLowerCase();
    var dot = lower.lastIndexOf(".");
    var ext = dot >= 0 ? lower.slice(dot) : "";
    if (ext === ".py" || ext === ".pyi") { return "python"; }
    if (ext === ".js" || ext === ".mjs" || ext === ".cjs" || ext === ".jsx" ||
        ext === ".ts" || ext === ".tsx") { return "javascript"; }
    if (ext === ".css" || ext === ".scss" || ext === ".less") { return "css"; }
    if (ext === ".html" || ext === ".htm" || ext === ".xml" || ext === ".vue" ||
        ext === ".svelte") { return "html"; }
    if (ext === ".sh" || ext === ".bash" || ext === ".zsh" || ext === ".fish") { return "shell"; }
    if (ext === ".json" || ext === ".jsonc") { return "json"; }
    if (ext === ".sql") { return "sql"; }
    if (ext === ".go") { return "go"; }
    if (ext === ".rs") { return "rust"; }
    if (ext === ".java" || ext === ".kt" || ext === ".swift") { return "java"; }
    if (ext === ".c" || ext === ".h" || ext === ".cpp" || ext === ".hpp" ||
        ext === ".cc" || ext === ".cxx") { return "c"; }
    return "text";
  }

  function filesCommentMarker(lang) {
    if (lang === "python" || lang === "shell" || lang === "text") { return "#"; }
    if (lang === "sql") { return "--"; }
    if (lang === "html") { return "<!--"; }
    if (lang === "css") { return "/*"; }
    return "//";
  }

  var FILE_KEYWORDS = {
    "def": 1, "class": 1, "return": 1, "if": 1, "else": 1, "elif": 1, "for": 1,
    "while": 1, "import": 1, "from": 1, "as": 1, "in": 1, "not": 1, "and": 1,
    "or": 1, "try": 1, "except": 1, "finally": 1, "with": 1, "pass": 1,
    "break": 1, "continue": 1, "lambda": 1, "yield": 1, "True": 1, "False": 1,
    "None": 1, "function": 1, "var": 1, "let": 1, "const": 1, "new": 1,
    "this": 1, "async": 1, "await": 1, "export": 1, "default": 1, "switch": 1,
    "case": 1, "throw": 1, "typeof": 1, "instanceof": 1, "null": 1,
    "undefined": 1, "true": 1, "false": 1, "public": 1, "private": 1,
    "protected": 1, "static": 1, "void": 1, "int": 1, "float": 1, "str": 1,
    "bool": 1, "struct": 1, "fn": 1, "pub": 1, "use": 1, "mod": 1, "impl": 1,
    "match": 1, "package": 1, "func": 1, "defer": 1, "go": 1, "type": 1,
    "interface": 1, "select": 1, "do": 1, "then": 1, "fi": 1, "done": 1,
    "esac": 1, "echo": 1, "local": 1, "include": 1, "define": 1, "enum": 1
  };

  function appendHighlightedLine(container, line, lang) {
    var text = String(line || "");
    var marker = filesCommentMarker(lang);
    var i = 0;
    var plain = "";
    function flushPlain() {
      if (plain) {
        container.appendChild(document.createTextNode(plain));
        plain = "";
      }
    }
    while (i < text.length) {
      if (marker && text.slice(i, i + marker.length) === marker) {
        flushPlain();
        container.appendChild(makeEl("span", "tok-com", text.slice(i)));
        return;
      }
      var ch = text.charAt(i);
      if (lang === "html" && marker === "<!--" && text.slice(i, i + 4) === "<!--") {
        flushPlain();
        container.appendChild(makeEl("span", "tok-com", text.slice(i)));
        return;
      }
      if (ch === '"' || ch === "'" || ch === "`") {
        flushPlain();
        var quoteChar = ch;
        var j = i + 1;
        while (j < text.length) {
          if (text.charAt(j) === "\\") {
            j += 2;
            continue;
          }
          if (text.charAt(j) === quoteChar) {
            j += 1;
            break;
          }
          j += 1;
        }
        container.appendChild(makeEl("span", "tok-str", text.slice(i, j)));
        i = j;
        continue;
      }
      if (/[A-Za-z_$]/.test(ch)) {
        var start = i;
        i += 1;
        while (i < text.length && /[A-Za-z0-9_$]/.test(text.charAt(i))) {
          i += 1;
        }
        var word = text.slice(start, i);
        if (FILE_KEYWORDS[word]) {
          flushPlain();
          container.appendChild(makeEl("span", "tok-kw", word));
        } else {
          plain += word;
        }
        continue;
      }
      plain += ch;
      i += 1;
    }
    flushPlain();
  }

  function renderFileTree() {
    fileTree.textContent = "";
    var root = state.files.rootDir;
    if (!root) {
      fileTree.appendChild(makeEl("div", "files-empty", "填写项目目录的完整路径后点「打开目录」"));
      fileTreeSummary.textContent = "尚未加载";
      return;
    }
    var children = state.files.children[root] || [];
    fileTreeSummary.textContent = root + " · " + children.length + " 项";
    if (!children.length) {
      fileTree.appendChild(makeEl("div", "files-empty", "这个目录是空的"));
      return;
    }
    renderTreeLevel(root, 0, fileTree);
  }

  function renderTreeLevel(dir, depth, container) {
    var entries = state.files.children[dir] || [];
    entries.forEach(function (entry) {
      var isDir = entry.type === "dir";
      var row = makeEl("div", "file-node");
      row.dataset.path = entry.path || "";
      row.dataset.name = entry.name || "";
      row.dataset.type = entry.type || "file";
      row.style.paddingLeft = (depth * 14 + 4) + "px";
      var expanded = !!state.files.expanded[entry.path];
      var main = makeEl("button", "file-node-main");
      main.type = "button";
      main.title = entry.path;
      main.appendChild(makeEl("span", "file-node-arrow", isDir ? (expanded ? "▾" : "▸") : " "));
      main.appendChild(makeEl("span", "file-node-name", entry.name));
      if (isDir) {
        main.addEventListener("click", function () {
          filesToggleDir(entry.path);
        });
      } else {
        if (!entry.previewable) {
          main.classList.add("is-muted");
        }
        main.addEventListener("click", function () {
          openFilePreview(entry.path, entry.name);
        });
      }
      row.appendChild(main);
      if (!isDir) {
        var openBtn = makeEl("button", "file-node-open", "浏览器");
        openBtn.type = "button";
        openBtn.title = "在浏览器里打开";
        openBtn.addEventListener("click", function (event) {
          event.stopPropagation();
          openFileInBrowser(entry.path);
        });
        row.appendChild(openBtn);
      }
      container.appendChild(row);
      if (isDir && expanded) {
        if (!state.files.children[entry.path]) {
          container.appendChild(makeEl("div", "files-tree-loading", "正在读取…"));
          loadTreeDir(entry.path);
        } else {
          renderTreeLevel(entry.path, depth + 1, container);
        }
      }
    });
  }

  function filesToggleDir(path) {
    state.files.expanded[path] = !state.files.expanded[path];
    renderFileTree();
    if (state.files.expanded[path] && !state.files.children[path]) {
      loadTreeDir(path);
    }
  }

  function loadTreeDir(dir) {
    return api("/api/files/tree?dir=" + encodeURIComponent(dir) + filesSessionQuery())
      .then(function (data) {
        var resolved = data.dir || dir;
        var entries = Array.isArray(data.entries) ? data.entries : [];
        state.files.children[dir] = entries;
        state.files.children[resolved] = entries;
        if (state.files.rootDir === dir) {
          state.files.rootDir = resolved;
        }
        renderFileTree();
        return data;
      })
      .catch(function (err) {
        toast("读取目录失败：" + (err && err.message ? err.message : "网络错误"));
      });
  }

  function filesLoadRoot() {
    var dir = fileTreeDir.value.trim();
    if (!dir) {
      toast("请先填写项目目录的完整路径");
      return Promise.resolve();
    }
    state.files.rootDir = dir;
    state.files.children = {};
    state.files.expanded = {};
    state.files.sessionId = state.activeId || "";
    fileTreeSummary.textContent = "正在读取…";
    return api("/api/files/tree?dir=" + encodeURIComponent(dir) + filesSessionQuery())
      .then(function (data) {
        var resolved = data.dir || dir;
        var entries = Array.isArray(data.entries) ? data.entries : [];
        state.files.rootDir = resolved;
        state.files.children = {};
        state.files.children[resolved] = entries;
        state.files.children[dir] = entries;
        state.files.expanded = {};
        if (fileTreeDir.value.trim() === dir) {
          fileTreeDir.value = resolved;
        }
        renderFileTree();
        return data;
      })
      .catch(function (err) {
        state.files.rootDir = "";
        fileTree.textContent = "";
        fileTree.appendChild(makeEl(
          "div",
          "files-empty",
          "读取目录失败：" + (err && err.message ? err.message : "网络错误")
        ));
        fileTreeSummary.textContent = "读取失败";
      });
  }

  function filesOnShow() {
    if (fileTreeDir.value.trim()) {
      if (!state.files.rootDir || state.files.sessionId !== (state.activeId || "")) {
        filesLoadRoot();
      }
      return;
    }
    if (state.files.rootDir) {
      fileTreeDir.value = state.files.rootDir;
      return;
    }
    api("/api/tasks").then(function (data) {
      var tasks = Array.isArray(data.tasks) ? data.tasks : [];
      var pick = "";
      for (var i = 0; i < tasks.length; i += 1) {
        var d = String(tasks[i].base_dir || tasks[i].workdir || "").trim();
        if (d) {
          pick = d;
          break;
        }
      }
      if (pick && !fileTreeDir.value.trim() && !state.files.rootDir) {
        fileTreeDir.value = pick;
        filesLoadRoot();
      } else {
        renderFileTree();
      }
    }).catch(function () {
      renderFileTree();
    });
  }

  function openFilePreview(path, name, force) {
    if (!force) {
      for (var i = 0; i < state.files.tabs.length; i += 1) {
        if (state.files.tabs[i].path === path) {
          state.files.activePath = path;
          renderFileTabs();
          renderFilePreview();
          return Promise.resolve();
        }
      }
    }
    return api("/api/files/preview?path=" + encodeURIComponent(path) + filesSessionQuery())
      .then(function (data) {
        var tabPath = data.path || path;
        for (var j = 0; j < state.files.tabs.length; j += 1) {
          if (state.files.tabs[j].path === tabPath) {
            state.files.tabs[j].name = data.name || name || tabPath;
            state.files.tabs[j].data = data;
            state.files.activePath = tabPath;
            renderFileTabs();
            renderFilePreview();
            return;
          }
        }
        state.files.tabs.push({
          path: tabPath,
          name: data.name || name || tabPath,
          data: data
        });
        state.files.activePath = tabPath;
        renderFileTabs();
        renderFilePreview();
      })
      .catch(function (err) {
        toast("预览失败：" + (err && err.message ? err.message : "网络错误"));
      });
  }

  function closeFileTab(path) {
    var idx = -1;
    for (var i = 0; i < state.files.tabs.length; i += 1) {
      if (state.files.tabs[i].path === path) {
        idx = i;
        break;
      }
    }
    if (idx < 0) {
      return;
    }
    state.files.tabs.splice(idx, 1);
    if (state.files.activePath === path) {
      var next = state.files.tabs[idx] || state.files.tabs[idx - 1];
      state.files.activePath = next ? next.path : "";
    }
    renderFileTabs();
    renderFilePreview();
  }

  function activeFileTab() {
    for (var i = 0; i < state.files.tabs.length; i += 1) {
      if (state.files.tabs[i].path === state.files.activePath) {
        return state.files.tabs[i];
      }
    }
    return null;
  }

  function renderFileTabs() {
    fileTabs.textContent = "";
    state.files.tabs.forEach(function (tab) {
      var wrap = makeEl("div", "file-tab");
      if (tab.path === state.files.activePath) {
        wrap.classList.add("is-active");
      }
      var main = makeEl("button", "file-tab-main", tab.name);
      main.type = "button";
      main.role = "tab";
      main.title = tab.path;
      main.addEventListener("click", function () {
        state.files.activePath = tab.path;
        renderFileTabs();
        renderFilePreview();
      });
      wrap.appendChild(main);
      var closeBtn = makeEl("button", "file-tab-close", "×");
      closeBtn.type = "button";
      closeBtn.title = "关闭";
      closeBtn.addEventListener("click", function (event) {
        event.stopPropagation();
        closeFileTab(tab.path);
      });
      wrap.appendChild(closeBtn);
      fileTabs.appendChild(wrap);
    });
  }

  function renderTextPreview(data) {
    var wrap = makeEl("div", "file-code");
    var sourceLines = Array.isArray(data.lines) ? data.lines : [];
    if (!sourceLines.length && data.content) {
      sourceLines = String(data.content).split(/\r?\n/).map(function (line, idx) {
        return { no: idx + 1, text: line };
      });
    }
    var lang = filesLanguage(data.name || "");
    sourceLines.forEach(function (item) {
      var row = makeEl("div", "code-line");
      row.appendChild(makeEl("span", "code-no", String(item.no)));
      var code = makeEl("span", "code-text");
      appendHighlightedLine(code, item.text, lang);
      row.appendChild(code);
      wrap.appendChild(row);
    });
    filePreview.appendChild(wrap);
    if (data.truncated) {
      filePreview.appendChild(makeEl("div", "file-trunc-note", "文件太大，只显示前 200KB"));
    }
  }

  function renderFilePreview() {
    var tab = activeFileTab();
    filePreview.textContent = "";
    if (!tab) {
      filePreviewToolbar.hidden = true;
      filePreview.appendChild(makeEl(
        "div",
        "file-preview-empty",
        "从左侧文件树点开文件就能在这里预览"
      ));
      return;
    }
    var data = tab.data || {};
    filePreviewToolbar.hidden = false;
    filePreviewName.textContent = tab.name;
    filePreviewMeta.textContent = filesKindLabel(data.kind) + " · " + formatSize(data.size || 0);

    if (data.kind === "text") {
      renderTextPreview(data);
      return;
    }
    if (data.kind === "markdown") {
      var md = makeEl("div", "file-markdown");
      // 渲染结果由后端安全渲染器生成（原 HTML 已全部转义），用 DOM 解析后逐节点插入
      try {
        var parsed = new DOMParser().parseFromString(data.html || "", "text/html");
        var body = parsed.body;
        while (body && body.firstChild) {
          md.appendChild(document.importNode(body.firstChild, true));
        }
      } catch (err) {
        md.textContent = data.content || "";
      }
      filePreview.appendChild(md);
      if (data.truncated) {
        filePreview.appendChild(makeEl("div", "file-trunc-note", "文件太大，只显示前 200KB"));
      }
      return;
    }
    if (data.kind === "image") {
      var imgWrap = makeEl("div", "file-image-wrap");
      var img = document.createElement("img");
      img.className = "file-image";
      img.src = data.url || "";
      img.alt = data.name || "图片预览";
      img.title = "点一下放大/缩小";
      img.addEventListener("click", function () {
        imgWrap.classList.toggle("is-zoomed");
        img.classList.toggle("is-zoomed");
      });
      imgWrap.appendChild(img);
      filePreview.appendChild(imgWrap);
      return;
    }
    if (data.kind === "pdf") {
      var frame = document.createElement("iframe");
      frame.className = "file-pdf-frame";
      frame.title = "PDF 预览";
      frame.src = data.url || "";
      filePreview.appendChild(frame);
      return;
    }
    var other = makeEl(
      "div",
      "file-preview-empty",
      "这种文件暂不支持预览（" + formatSize(data.size || 0) + "），可以在浏览器里打开试试"
    );
    filePreview.appendChild(other);
  }

  function filesBindEvents() {
    if (filesOpenBtn) {
      filesOpenBtn.addEventListener("click", function () {
        setView(state.view === "files" ? "chat" : "files");
      });
    }
    if (filesBackBtn) {
      filesBackBtn.addEventListener("click", function () { setView("chat"); });
    }
    if (fileTreeLoadBtn) {
      fileTreeLoadBtn.addEventListener("click", function () { filesLoadRoot(); });
    }
    if (fileTreeRefreshBtn) {
      fileTreeRefreshBtn.addEventListener("click", function () {
        if (!fileTreeDir.value.trim()) {
          toast("请先填写项目目录的完整路径");
          return;
        }
        filesLoadRoot().then(function () {
          var tab = activeFileTab();
          if (tab) {
            openFilePreview(tab.path, tab.name, true);
          }
        });
      });
    }
    if (fileTreeDir) {
      fileTreeDir.addEventListener("keydown", function (event) {
        if (event.key === "Enter") {
          event.preventDefault();
          filesLoadRoot();
        }
      });
    }
    if (fileOpenBrowserBtn) {
      fileOpenBrowserBtn.addEventListener("click", function () {
        var tab = activeFileTab();
        if (tab) {
          openFileInBrowser(tab.path);
        }
      });
    }
  }

  // ---------- T19a 内置浏览器与设计模式 ----------

  function browserResolveTarget(input) {
    var text = String(input || "").trim();
    if (!text) {
      return null;
    }
    if (/^file:\/\//i.test(text)) {
      try {
        var local = decodeURIComponent(text.replace(/^file:\/\//i, ""));
        if (/^\/[A-Za-z]:/.test(local)) {
          local = local.slice(1);
        }
        text = local;
      } catch (err) {}
    }
    if (/^https?:\/\//i.test(text)) {
      return { input: text, src: text, localPath: "" };
    }
    return { input: text, src: filesRawUrl(text), localPath: text };
  }

  function browserIsSameOriginSrc(src) {
    if (!src) {
      return false;
    }
    if (src.charAt(0) === "/") {
      return true;
    }
    try {
      var url = new URL(src, window.location.href);
      return url.origin === window.location.origin;
    } catch (err) {
      return false;
    }
  }

  function browserFrameWin() {
    try {
      return browserFrame.contentWindow;
    } catch (err) {
      return null;
    }
  }

  function browserFrameDoc() {
    try {
      if (browserFrame.contentDocument) {
        return browserFrame.contentDocument;
      }
      var win = browserFrame.contentWindow;
      return win ? win.document : null;
    } catch (err) {
      return null;
    }
  }

  function browserSyncDesignButton() {
    var cross = state.browser.hasPage && !state.browser.sameOrigin;
    var canDesign = state.browser.hasPage && state.browser.sameOrigin;
    browserDesignBtn.disabled = !canDesign;
    var active = state.browser.designMode && canDesign;
    browserDesignBtn.classList.toggle("is-active", active);
    browserDesignBtn.setAttribute("aria-pressed", active ? "true" : "false");
    if (cross) {
      browserHint.textContent = "跨域页面读不到样式，要抓请打开本地文件或本地起服务的页面";
      browserHint.classList.add("is-warn");
    } else if (canDesign) {
      browserHint.textContent = "同源页面可开启设计模式：悬停高亮，点一下选中元素，Esc 退出。";
      browserHint.classList.remove("is-warn");
    } else {
      browserHint.textContent = "输入本地文件绝对路径或 http(s) 地址打开页面。跨域页面读不到样式，要抓请打开本地文件或本地起服务的页面";
      browserHint.classList.remove("is-warn");
    }
  }

  function syncBrowserControls() {
    browserNavBackBtn.disabled = state.browser.index <= 0;
    browserNavForwardBtn.disabled = state.browser.index >= state.browser.history.length - 1;
    browserNavReloadBtn.disabled = !state.browser.hasPage;
    browserExternalBtn.disabled = !state.browser.hasPage && !browserUrlInput.value.trim();
    browserSyncDesignButton();
  }

  function browserInjectDesignScriptOnce(script) {
    var win = browserFrameWin();
    var doc = browserFrameDoc();
    if (!win || !doc) {
      return false;
    }
    if (win.__agentRouterDesignMode || doc.getElementById("__ar-design-overlay")) {
      return false;
    }
    var el = doc.createElement("script");
    el.textContent = script;
    (doc.head || doc.documentElement).appendChild(el);
    if (el.parentNode) {
      el.parentNode.removeChild(el);
    }
    return true;
  }

  function browserEnsureDesignScript() {
    if (state.browser.designScript) {
      return Promise.resolve(state.browser.designScript);
    }
    return api("/api/files/design-script").then(function (data) {
      state.browser.designScript = data.script || "";
      return state.browser.designScript;
    });
  }

  function browserExitDesignMode() {
    var win = browserFrameWin();
    if (win) {
      try {
        if (typeof win.__agentRouterDesignCleanup === "function") {
          win.__agentRouterDesignCleanup();
        } else {
          win.__agentRouterDesignMode = false;
        }
      } catch (err) {}
    }
    state.browser.designMode = false;
    browserSyncDesignButton();
  }

  function browserSetDesignMode(on) {
    if (!on) {
      browserExitDesignMode();
      return;
    }
    if (!state.browser.hasPage || !state.browser.sameOrigin) {
      toast("跨域页面读不到样式，要抓请打开本地文件或本地起服务的页面");
      browserSyncDesignButton();
      return;
    }
    browserEnsureDesignScript().then(function (script) {
      if (!script) {
        toast("设计模式脚本是空的");
        return;
      }
      var injected = browserInjectDesignScriptOnce(script);
      var win = browserFrameWin();
      if (!injected) {
        if (win && win.__agentRouterDesignMode) {
          state.browser.designMode = true;
          browserSyncDesignButton();
          return;
        }
        try {
          if (win) {
            win.eval(script);
          }
        } catch (err) {
          toast("注入设计模式失败：" + (err && err.message ? err.message : "未知错误"));
          return;
        }
      }
      state.browser.designMode = true;
      browserSyncDesignButton();
      toast("设计模式已开启：悬停高亮，点一下选中，Esc 退出");
    }).catch(function (err) {
      toast("加载设计模式脚本失败：" + (err && err.message ? err.message : "网络错误"));
    });
  }

  function browserNavigate(target, pushHistory) {
    if (!target) {
      return;
    }
    browserExitDesignMode();
    if (pushHistory) {
      var hist = state.browser.history.slice(0, state.browser.index + 1);
      hist.push(target);
      state.browser.history = hist;
      state.browser.index = hist.length - 1;
    }
    state.browser.target = target;
    state.browser.hasPage = true;
    state.browser.sameOrigin = browserIsSameOriginSrc(target.src);
    state.browser.selected = null;
    state.browser.localPath = target.localPath || "";
    state.browser.url = target.localPath || target.input || target.src;
    browserUrlInput.value = target.localPath || target.input || target.src;
    renderDesignPanel(null);
    browserFrame.src = target.src;
    syncBrowserControls();
  }

  function browserHistoryGo(delta) {
    var next = state.browser.index + delta;
    if (next < 0 || next >= state.browser.history.length) {
      return;
    }
    state.browser.index = next;
    browserNavigate(state.browser.history[next], false);
  }

  function browserOpenFromInput() {
    var target = browserResolveTarget(browserUrlInput.value);
    if (!target) {
      toast("先输入本地文件路径或 http(s) 地址");
      return;
    }
    browserNavigate(target, true);
  }

  function browserReload() {
    if (!state.browser.target) {
      toast("还没有打开页面");
      return;
    }
    try {
      var win = browserFrameWin();
      if (state.browser.sameOrigin && win && win.location) {
        win.location.reload();
        return;
      }
    } catch (err) {}
    browserFrame.src = state.browser.target.src;
  }

  function browserOpenExternal() {
    var target = state.browser.target;
    if (!target) {
      target = browserResolveTarget(browserUrlInput.value);
    }
    if (!target) {
      toast("先输入要打开的地址或路径");
      return;
    }
    var url = target.src;
    if (url.charAt(0) === "/") {
      url = window.location.origin + url;
    }
    window.open(url, "_blank", "noopener");
  }

  function openFileInBrowser(path) {
    var target = { input: path, src: filesRawUrl(path), localPath: path };
    setView("browser");
    browserNavigate(target, true);
  }

  function renderDesignPanel(data) {
    designStyles.textContent = "";
    if (!data) {
      designSelector.textContent = "未选中元素";
      designHtml.textContent = "打开同源页面后点「设计模式」，鼠标悬停高亮，点一下选中元素";
      designCopyBtn.disabled = true;
      return;
    }
    designSelector.textContent = (data.selector || "") +
      "（" + (data.width || 0) + "×" + (data.height || 0) + "）";
    designHtml.textContent = data.outerHTML || "";
    var styles = data.styles || {};
    var keys = Object.keys(styles);
    keys.forEach(function (key) {
      var row = makeEl("div", "design-style-row");
      row.appendChild(makeEl("span", "design-style-key", key));
      row.appendChild(makeEl("span", "design-style-val", String(styles[key])));
      designStyles.appendChild(row);
    });
    designCopyBtn.disabled = false;
  }

  function designTaskText(data) {
    var filePath = state.browser.localPath || state.browser.url || "";
    if (!filePath && state.browser.target) {
      filePath = state.browser.target.localPath || state.browser.target.input || state.browser.target.src || "";
    }
    if (!filePath && data && data.url) {
      filePath = data.url;
    }
    var lines = [
      "【设计模式选中元素】",
      "文件路径：" + (filePath || "未知"),
      "页面地址：" + ((data && data.url) || (state.browser.target && state.browser.target.src) || ""),
      "选中元素：" + ((data && data.selector) || "") +
        "（" + ((data && data.width) || 0) + "×" + ((data && data.height) || 0) + "）",
      "HTML：",
      ((data && data.outerHTML) || ""),
      "关键样式："
    ];
    var styles = (data && data.styles) || {};
    Object.keys(styles).forEach(function (key) {
      lines.push("  " + key + ": " + styles[key]);
    });
    return lines.join("\n");
  }

  function designCopyToComposer() {
    if (!state.browser.selected) {
      toast("先在设计模式里点一下要抓的元素");
      return;
    }
    var text = designTaskText(state.browser.selected);
    var current = messageInput.value.trim();
    messageInput.value = current ? (current + "\n\n" + text) : text;
    autoResize();
    setView("chat");
    messageInput.focus();
    try {
      messageInput.setSelectionRange(messageInput.value.length, messageInput.value.length);
    } catch (err) {}
    toast("已把选中元素的 HTML、样式和文件路径放进输入框，可修改后再发送");
  }

  function browserBindEvents() {
    if (browserOpenBtn) {
      browserOpenBtn.addEventListener("click", function () {
        setView(state.view === "browser" ? "chat" : "browser");
      });
    }
    if (browserBackBtn) {
      browserBackBtn.addEventListener("click", function () { setView("chat"); });
    }
    if (browserNavBackBtn) {
      browserNavBackBtn.addEventListener("click", function () { browserHistoryGo(-1); });
    }
    if (browserNavForwardBtn) {
      browserNavForwardBtn.addEventListener("click", function () { browserHistoryGo(1); });
    }
    if (browserNavReloadBtn) {
      browserNavReloadBtn.addEventListener("click", browserReload);
    }
    if (browserGoBtn) {
      browserGoBtn.addEventListener("click", browserOpenFromInput);
    }
    if (browserUrlInput) {
      browserUrlInput.addEventListener("keydown", function (event) {
        if (event.key === "Enter") {
          event.preventDefault();
          browserOpenFromInput();
        }
      });
      browserUrlInput.addEventListener("input", syncBrowserControls);
    }
    document.addEventListener("keydown", function (event) {
      if (event.key === "Escape" && state.browser.designMode) {
        browserExitDesignMode();
      }
    });
    if (browserExternalBtn) {
      browserExternalBtn.addEventListener("click", browserOpenExternal);
    }
    if (browserDesignBtn) {
      browserDesignBtn.addEventListener("click", function () {
        if (state.browser.designMode) {
          browserSetDesignMode(false);
        } else {
          browserSetDesignMode(true);
        }
      });
    }
    if (browserFrame) {
      browserFrame.addEventListener("load", function () {
        if (state.browser.designMode) {
          state.browser.designMode = false;
        }
        if (state.browser.target) {
          state.browser.sameOrigin = browserIsSameOriginSrc(state.browser.target.src);
        }
        syncBrowserControls();
      });
    }
    if (designCopyBtn) {
      designCopyBtn.addEventListener("click", designCopyToComposer);
    }
    window.addEventListener("message", function (event) {
      var win = browserFrameWin();
      if (!win || event.source !== win) {
        return;
      }
      var data = event.data || {};
      if (data.type === "agent-router-design-select") {
        state.browser.selected = data;
        state.browser.designMode = true;
        renderDesignPanel(data);
        browserSyncDesignButton();
      } else if (data.type === "agent-router-design-exit") {
        state.browser.designMode = false;
        browserSyncDesignButton();
      }
    });
    syncBrowserControls();
  }

  // ==========================================================================
  // T19b 桌面体验（下半）：分屏、快捷键、命令面板、语音输入、电脑操作、手机
  // ==========================================================================

  var SPLIT_STORAGE_KEY = "agent-router.splitView";
  var AUTOSCROLL_KEY = "agent-router.autoScroll";
  var SPLIT_VIEWS = [
    { view: "chat", label: "聊天" },
    { view: "files", label: "工作区" },
    { view: "convert", label: "转换" },
    { view: "understand", label: "看懂它" },
    { view: "plugins", label: "插件库" },
    { view: "browser", label: "浏览器" },
    { view: "map", label: "地图" },
    { view: "automation", label: "自动化" },
    { view: "phone", label: "手机" },
    { view: "computer", label: "电脑操作" },
    { view: "git", label: "Git" },
    { view: "settings", label: "设置" }
  ];
  var MAIN_TAB_DEFS = SPLIT_VIEWS.slice();

  var DEFAULT_SHORTCUTS = [
    { keys: "Ctrl+Enter", desc: "发送输入框内容" },
    { keys: "Ctrl+K", desc: "打开命令面板（搜页签与动作，回车执行）" },
    { keys: "Ctrl+1…Ctrl+9", desc: "切换主面板页签（输入框聚焦时不抢占）" },
    { keys: "Ctrl+\\", desc: "开关分屏" },
    { keys: "Esc", desc: "关闭弹窗 / 退出设计模式" },
    { keys: "Ctrl+Shift+S", desc: "开关自动滚动" }
  ];

  function splitViewLabel(view) {
    for (var i = 0; i < SPLIT_VIEWS.length; i += 1) {
      if (SPLIT_VIEWS[i].view === view) {
        return SPLIT_VIEWS[i].label;
      }
    }
    return view;
  }

  function isSplitView(view) {
    for (var i = 0; i < SPLIT_VIEWS.length; i += 1) {
      if (SPLIT_VIEWS[i].view === view) {
        return true;
      }
    }
    return false;
  }

  // 分屏比例纯函数：夹紧在 20%–80%，坏值回落到 50%
  function clampSplitRatio(value) {
    var num = Number(value);
    if (value === null || value === "" || isNaN(num)) {
      return 50;
    }
    if (num === Infinity) {
      return 80;
    }
    if (num === -Infinity) {
      return 20;
    }
    if (num < 20) {
      return 20;
    }
    if (num > 80) {
      return 80;
    }
    return num;
  }

  function loadDesktopPrefs() {
    try {
      var rawAuto = window.localStorage.getItem(AUTOSCROLL_KEY);
      if (rawAuto === "0" || rawAuto === "false") {
        state.autoScroll = false;
      }
    } catch (e) {
      /* localStorage 不可用时忽略 */
    }
    try {
      var raw = window.localStorage.getItem(SPLIT_STORAGE_KEY);
      if (raw) {
        var saved = JSON.parse(raw);
        if (saved && typeof saved === "object") {
          state.split.enabled = !!saved.enabled;
          state.split.ratio = clampSplitRatio(saved.ratio);
          state.split.left = isSplitView(saved.left) ? saved.left : "chat";
          state.split.right = isSplitView(saved.right) ? saved.right : "files";
          if (state.split.left === state.split.right) {
            state.split.right = state.split.left === "chat" ? "files" : "chat";
          }
        }
      }
    } catch (e) {
      /* 坏数据就用默认值 */
    }
  }

  function saveSplitState() {
    try {
      window.localStorage.setItem(SPLIT_STORAGE_KEY, JSON.stringify({
        enabled: !!state.split.enabled,
        ratio: clampSplitRatio(state.split.ratio),
        left: state.split.left,
        right: state.split.right
      }));
    } catch (e) {
      /* 隐私模式忽略 */
    }
  }

  function saveAutoScrollPref() {
    try {
      window.localStorage.setItem(AUTOSCROLL_KEY, state.autoScroll ? "1" : "0");
    } catch (e) {
      /* 忽略 */
    }
  }

  function panelForSplitView(view) {
    if (view === "chat") { return panelChat ? [panelChat] : []; }
    if (view === "files") { return panelFiles ? [panelFiles] : []; }
    if (view === "convert") { return panelConvert ? [panelConvert] : []; }
    if (view === "understand") { return panelUnderstand ? [panelUnderstand] : []; }
    if (view === "plugins") { return panelPlugins ? [panelPlugins] : []; }
    if (view === "browser") { return panelBrowser ? [panelBrowser] : []; }
    if (view === "map") { return panelMap ? [panelMap] : []; }
    if (view === "automation") { return panelAutomation ? [panelAutomation] : []; }
    if (view === "phone") { return panelPhone ? [panelPhone] : []; }
    if (view === "computer") { return panelComputer ? [panelComputer] : []; }
    if (view === "git") { return panelGit ? [panelGit] : []; }
    if (view === "settings") { return panelSettings ? [panelSettings] : []; }
    if (view === "mobile") { return panelMobile ? [panelMobile] : []; }
    return [];
  }

  function normalPanelElements() {
    var ids = ["panel-sessions", "panel-chat", "panel-task", "panel-git", "panel-settings", "panel-mobile",
      "panel-map", "panel-automation", "panel-files", "panel-convert", "panel-understand", "panel-plugins", "panel-browser",
      "panel-phone", "panel-computer"];
    var out = [];
    for (var i = 0; i < ids.length; i += 1) {
      var el = document.getElementById(ids[i]);
      if (el) {
        out.push(el);
      }
    }
    return out;
  }

  function clearSplitBodies() {
    var bodies = [splitBodyLeft, splitBodyRight];
    for (var i = 0; i < bodies.length; i += 1) {
      var body = bodies[i];
      if (!body) { continue; }
      while (body.firstChild) {
        workspace.appendChild(body.firstChild);
      }
    }
  }

  function restorePanelsToWorkspace() {
    clearSplitBodies();
    var panels = normalPanelElements();
    for (var i = 0; i < panels.length; i += 1) {
      workspace.appendChild(panels[i]);
    }
    if (splitRoot) {
      workspace.appendChild(splitRoot);
    }
  }

  function splitSyncButton() {
    if (!splitToggleBtn) { return; }
    splitToggleBtn.classList.toggle("is-active", !!state.split.enabled);
    splitToggleBtn.setAttribute("aria-pressed", state.split.enabled ? "true" : "false");
  }

  function renderSplitTabs() {
    var defs = [
      { side: "left", el: splitTabsLeft },
      { side: "right", el: splitTabsRight }
    ];
    for (var d = 0; d < defs.length; d += 1) {
      var container = defs[d].el;
      if (!container) { continue; }
      var side = defs[d].side;
      container.textContent = "";
      for (var i = 0; i < SPLIT_VIEWS.length; i += 1) {
        var item = SPLIT_VIEWS[i];
        var active = state.split[side] === item.view;
        var btn = makeEl("button", "split-tab" + (active ? " is-active" : ""), item.label);
        btn.type = "button";
        btn.dataset.side = side;
        btn.dataset.view = item.view;
        btn.setAttribute("role", "tab");
        btn.setAttribute("aria-selected", active ? "true" : "false");
        container.appendChild(btn);
      }
    }
  }

  function splitShownSideEffects(side, view) {
    if (view === "files" && typeof filesOnShow === "function") {
      filesOnShow();
    } else if (view === "browser" && typeof syncBrowserControls === "function") {
      syncBrowserControls();
    } else if (view === "map") {
      window.setTimeout(mapResize, 0);
      if (!state.map.listLoaded && typeof mapLoadList === "function") {
        mapLoadList();
      }
    } else if (view === "automation" && typeof loadAutomation === "function") {
      loadAutomation();
    } else if (view === "phone") {
      phoneOnShow();
    } else if (view === "computer") {
      computerOnShow();
    } else if (view === "convert") {
      loadEngines(false);
      loadConvertJobs();
      loadConvertFormats(false).catch(function () {});
    } else if (view === "plugins") {
      loadPlugins();
      loadPluginSources();
    }
  }

  function applySplitLayout() {
    if (!state.split.enabled || !splitRoot) {
      return;
    }
    state.split.ratio = clampSplitRatio(state.split.ratio);
    if (!isSplitView(state.split.left)) { state.split.left = "chat"; }
    if (!isSplitView(state.split.right)) { state.split.right = "files"; }
    if (state.split.left === state.split.right) {
      state.split.right = state.split.left === "chat" ? "files" : "chat";
    }
    workspace.classList.add("is-split");
    splitRoot.hidden = false;
    clearSplitBodies();
    var leftPanels = panelForSplitView(state.split.left);
    for (var i = 0; i < leftPanels.length; i += 1) {
      splitBodyLeft.appendChild(leftPanels[i]);
    }
    var rightPanels = panelForSplitView(state.split.right);
    for (var j = 0; j < rightPanels.length; j += 1) {
      splitBodyRight.appendChild(rightPanels[j]);
    }
    splitRoot.style.setProperty("--split-left", state.split.ratio + "%");
    splitRoot.style.setProperty("--split-top", state.split.ratio + "%");
    renderSplitTabs();
    splitSyncButton();
    splitShownSideEffects("left", state.split.left);
    splitShownSideEffects("right", state.split.right);
  }

  function exitSplitMode() {
    workspace.classList.remove("is-split");
    if (splitRoot) {
      splitRoot.hidden = true;
    }
    restorePanelsToWorkspace();
    splitSyncButton();
  }

  function setSplitEnabled(enabled) {
    state.split.enabled = !!enabled;
    if (state.split.enabled) {
      applySplitLayout();
      saveSplitState();
      toast("已打开分屏（拖动中间分隔条改比例，Ctrl+\\ 关闭）");
    } else {
      exitSplitMode();
      saveSplitState();
      toast("已关闭分屏");
      if (state.view) {
        var current = state.view;
        state.view = "";
        setView(current);
      }
    }
  }

  function splitSetView(side, view) {
    if (!isSplitView(view) || !state.split.enabled) {
      return;
    }
    if (side !== "left" && side !== "right") {
      side = "left";
    }
    var other = side === "left" ? "right" : "left";
    var oldView = state.split[side];
    if (state.split[other] === view) {
      state.split[other] = oldView;
      if (state.split[other] === view) {
        state.split[other] = view === "chat" ? "files" : "chat";
      }
    }
    state.split[side] = view;
    state.split.focus = side;
    applySplitLayout();
    saveSplitState();
  }

  function splitDividerMove(event) {
    if (!state.split.dragging || !splitRoot) {
      return;
    }
    var rect = splitRoot.getBoundingClientRect();
    var stacked = window.matchMedia("(max-width: 900px)").matches;
    var raw = stacked
      ? ((event.clientY - rect.top) / rect.height) * 100
      : ((event.clientX - rect.left) / rect.width) * 100;
    state.split.ratio = clampSplitRatio(raw);
    splitRoot.style.setProperty("--split-left", state.split.ratio + "%");
    splitRoot.style.setProperty("--split-top", state.split.ratio + "%");
  }

  function splitDividerUp() {
    if (!state.split.dragging) {
      return;
    }
    state.split.dragging = false;
    if (splitDivider) {
      splitDivider.classList.remove("is-dragging");
    }
    document.removeEventListener("pointermove", splitDividerMove);
    document.removeEventListener("pointerup", splitDividerUp);
    document.removeEventListener("pointercancel", splitDividerUp);
    saveSplitState();
  }

  function splitDividerDown(event) {
    if (!state.split.enabled) {
      return;
    }
    event.preventDefault();
    state.split.dragging = true;
    if (splitDivider) {
      splitDivider.classList.add("is-dragging");
    }
    document.addEventListener("pointermove", splitDividerMove);
    document.addEventListener("pointerup", splitDividerUp);
    document.addEventListener("pointercancel", splitDividerUp);
  }

  // ---------- 快捷键、命令面板与快捷键清单 ----------

  function paletteFallback() {
    var items = [
      { id: "new_session", title: "新建会话", keywords: "新建 会话", desc: "新建一个会话并切到聊天" },
      { id: "toggle_split", title: "开关分屏", keywords: "分屏 左右", desc: "打开或关闭左右分屏" },
      { id: "toggle_design", title: "开关设计模式", keywords: "设计模式 浏览器", desc: "在浏览器页签里进入或退出设计模式" },
      { id: "toggle_autoscroll", title: "开关自动滚动", keywords: "自动滚动 滚动", desc: "开关聊天区自动滚动" },
      { id: "run_template", title: "立即跑当前模板", keywords: "模板 运行 自动化", desc: "立即运行当前任务模板" },
      { id: "stop_task", title: "停止当前任务", keywords: "停止 任务", desc: "停止正在跑的任务" },
      { id: "voice_input", title: "语音输入", keywords: "语音 麦克风", desc: "打开或关闭语音输入" },
      { id: "show_shortcuts", title: "打开快捷键清单", keywords: "快捷键 帮助", desc: "显示全部快捷键" }
    ];
    for (var i = 0; i < SPLIT_VIEWS.length; i += 1) {
      items.push({
        id: "switch_tab:" + SPLIT_VIEWS[i].view,
        title: "切到" + SPLIT_VIEWS[i].label + "页",
        keywords: SPLIT_VIEWS[i].label + " 页签",
        desc: "主面板显示" + SPLIT_VIEWS[i].label
      });
    }
    return items;
  }

  function loadDesktopMeta() {
    return api("/api/desktop/shortcuts").then(function (data) {
      if (data) {
        state.shortcuts.shortcuts = Array.isArray(data.shortcuts) ? data.shortcuts : [];
        state.shortcuts.palette = Array.isArray(data.palette) ? data.palette : [];
        state.shortcuts.loaded = true;
      }
      if (state.palette.open) {
        renderPalette(commandPaletteInput ? commandPaletteInput.value : "");
      }
      if (shortcutsModal && !shortcutsModal.hidden) {
        renderShortcutList();
      }
    }).catch(function () {
      state.shortcuts.loaded = true;
    });
  }

  // T46：「? 快捷键」弹窗里的「智能体快捷键」动态列表（名字 + 键位 + 切到它的聊天窗口）
  function renderShortcutAgentList() {
    if (!shortcutAgentList) { return; }
    shortcutAgentList.textContent = "";
    var items = (Array.isArray(state.agents.items) ? state.agents.items : []).filter(function (item) {
      return !!(item && item.id && normalizeHotkeyString(item.hotkey));
    });
    if (!items.length) {
      shortcutAgentList.appendChild(makeEl(
        "li",
        "shortcut-row shortcut-empty",
        "还没有智能体设置快捷键（在左侧智能体「编辑」里设置）"
      ));
      return;
    }
    items.forEach(function (item) {
      var li = makeEl("li", "shortcut-row shortcut-agent-row");
      li.appendChild(makeEl("kbd", "shortcut-keys", hotkeyDisplayText(item.hotkey)));
      var desc = makeEl("span", "shortcut-desc");
      desc.appendChild(makeEl("span", "shortcut-agent-name", item.name || "未命名智能体"));
      desc.appendChild(document.createTextNode(" · 切到它的聊天窗口"));
      li.appendChild(desc);
      shortcutAgentList.appendChild(li);
    });
  }

  function renderShortcutList() {
    if (!shortcutList) { return; }
    shortcutList.textContent = "";
    var shortcuts = state.shortcuts.shortcuts.length ? state.shortcuts.shortcuts : DEFAULT_SHORTCUTS;
    for (var i = 0; i < shortcuts.length; i += 1) {
      var item = shortcuts[i];
      var li = makeEl("li", "shortcut-row");
      li.appendChild(makeEl("kbd", "shortcut-keys", item.keys || ""));
      li.appendChild(makeEl("span", "shortcut-desc", item.desc || ""));
      shortcutList.appendChild(li);
    }
    renderShortcutAgentList();
  }

  function openShortcutsModal() {
    if (!shortcutsModal) { return; }
    renderShortcutList();
    shortcutsModal.hidden = false;
    if (!state.shortcuts.loaded) {
      loadDesktopMeta();
    }
    if (!state.agents.loaded) {
      loadAgents().then(function () {
        if (shortcutsModal && !shortcutsModal.hidden) {
          renderShortcutAgentList();
        }
      });
    }
  }

  function closeShortcutsModal() {
    if (shortcutsModal) {
      shortcutsModal.hidden = true;
    }
  }

  function renderPalette(query) {
    if (!commandPaletteList) { return; }
    var q = String(query || "").trim().toLowerCase();
    var all = state.shortcuts.palette.length ? state.shortcuts.palette : paletteFallback();
    var filtered = [];
    for (var i = 0; i < all.length; i += 1) {
      var item = all[i];
      var hay = [item.title || "", item.keywords || "", item.desc || "", item.id || ""].join(" ").toLowerCase();
      if (!q || hay.indexOf(q) !== -1) {
        filtered.push(item);
      }
    }
    state.palette.items = filtered;
    if (state.palette.activeIndex >= filtered.length) {
      state.palette.activeIndex = filtered.length ? filtered.length - 1 : 0;
    }
    if (state.palette.activeIndex < 0) {
      state.palette.activeIndex = 0;
    }
    commandPaletteList.textContent = "";
    if (!filtered.length) {
      commandPaletteList.appendChild(makeEl("li", "palette-empty", "没有匹配的页签或动作"));
      return;
    }
    for (var j = 0; j < filtered.length; j += 1) {
      var entry = filtered[j];
      var li = makeEl("li", "palette-row");
      var btn = makeEl("button", "palette-item" + (j === state.palette.activeIndex ? " is-active" : ""));
      btn.type = "button";
      btn.dataset.paletteId = entry.id || "";
      btn.appendChild(makeEl("span", "palette-title", entry.title || entry.id || ""));
      if (entry.desc) {
        btn.appendChild(makeEl("span", "palette-desc", entry.desc));
      }
      li.appendChild(btn);
      commandPaletteList.appendChild(li);
    }
  }

  function openCommandPalette() {
    if (!commandPaletteModal) { return; }
    state.palette.open = true;
    state.palette.activeIndex = 0;
    commandPaletteModal.hidden = false;
    if (commandPaletteInput) {
      commandPaletteInput.value = "";
      renderPalette("");
      commandPaletteInput.focus();
    } else {
      renderPalette("");
    }
    if (!state.shortcuts.loaded) {
      loadDesktopMeta();
    }
  }

  function closeCommandPalette() {
    if (commandPaletteModal) {
      commandPaletteModal.hidden = true;
    }
    state.palette.open = false;
  }

  function runCurrentTemplateFromPalette() {
    return api("/api/templates").then(function (data) {
      var templates = Array.isArray(data.templates) ? data.templates : [];
      if (!templates.length) {
        toast("还没有任务模板，请先到自动化页签新建模板");
        return null;
      }
      var chosen = null;
      if (state.automation.selectedTemplateId) {
        for (var i = 0; i < templates.length; i += 1) {
          if (templates[i].id === state.automation.selectedTemplateId) {
            chosen = templates[i];
            break;
          }
        }
      }
      if (!chosen) {
        for (var j = 0; j < templates.length; j += 1) {
          if (templates[j].enabled) {
            chosen = templates[j];
            break;
          }
        }
      }
      if (!chosen) { chosen = templates[0]; }
      return apiJson("/api/templates/run", "POST", { id: chosen.id }).then(function (res) {
        toast("已立即运行模板：" + (chosen.name || chosen.id) + (res && res.task_id ? "（任务 " + String(res.task_id).slice(0, 8) + "）" : ""));
        loadTaskOverview();
        if (state.activeId) {
          loadSessionTasks(state.activeId);
          loadMessages(state.activeId).catch(function () {});
        }
        return res;
      });
    }).catch(function (err) {
      toast("运行模板失败：" + (err && err.message ? err.message : "网络错误"));
    });
  }

  function stopAnyActiveTask() {
    var tid = "";
    if (state.task && isTaskActive(state.task.status)) {
      tid = state.task.id;
    }
    if (!tid && state.computer.tasks) {
      for (var i = 0; i < state.computer.tasks.length; i += 1) {
        if (isTaskActive(state.computer.tasks[i].status)) {
          tid = state.computer.tasks[i].id;
          break;
        }
      }
    }
    if (!tid && state.overviewTasks) {
      for (var j = 0; j < state.overviewTasks.length; j += 1) {
        if (isTaskActive(state.overviewTasks[j].status)) {
          tid = state.overviewTasks[j].id;
          break;
        }
      }
    }
    if (!tid) {
      toast("当前没有可停止的任务");
      return;
    }
    apiJson("/api/tasks/" + encodeURIComponent(tid) + "/stop", "POST", {}).then(function (data) {
      toast("已停止当前任务");
      if (state.task && state.task.id === tid && data && data.task) {
        state.task = data.task;
        renderTask();
      }
      refreshAfterTaskAction(tid);
    }).catch(function (err) {
      toast("停止失败：" + (err && err.message ? err.message : "网络错误"));
    });
  }

  function executePaletteAction(actionId) {
    closeCommandPalette();
    if (!actionId) { return; }
    if (actionId === "new_session") {
      newSessionBtn.click();
      return;
    }
    if (actionId === "toggle_split") {
      setSplitEnabled(!state.split.enabled);
      return;
    }
    if (actionId === "toggle_design") {
      if (!viewVisibleSomewhere("browser")) {
        if (state.split.enabled) {
          splitSetView("left", "browser");
        } else {
          setView("browser");
        }
      }
      browserSetDesignMode(!state.browser.designMode);
      toast(state.browser.designMode ? "已打开设计模式" : "已退出设计模式");
      return;
    }
    if (actionId === "toggle_autoscroll") {
      toggleAutoScroll();
      return;
    }
    if (actionId === "run_template") {
      runCurrentTemplateFromPalette();
      return;
    }
    if (actionId === "stop_task") {
      stopAnyActiveTask();
      return;
    }
    if (actionId === "voice_input") {
      toggleVoiceInput();
      return;
    }
    if (actionId === "show_shortcuts") {
      openShortcutsModal();
      return;
    }
    if (actionId.indexOf("switch_tab:") === 0) {
      switchMainTab(actionId.slice("switch_tab:".length));
    }
  }

  function switchMainTab(view) {
    if (!isSplitView(view) && view !== "sessions" && view !== "task") {
      return;
    }
    if (state.split.enabled && workspace.classList.contains("is-split") && isSplitView(view)) {
      splitSetView("left", view);
      state.view = view;
      workspace.dataset.view = view;
      var tabs = tabbar.querySelectorAll(".tab-btn");
      for (var i = 0; i < tabs.length; i += 1) {
        var active = tabs[i].dataset.view === view;
        tabs[i].classList.toggle("is-active", active);
        tabs[i].setAttribute("aria-pressed", active ? "true" : "false");
      }
      return;
    }
    setView(view);
  }

  function toggleAutoScroll() {
    state.autoScroll = !state.autoScroll;
    saveAutoScrollPref();
    if (state.autoScroll) {
      feedScroll.scrollTop = feedScroll.scrollHeight;
      toast("已开启自动滚动");
    } else {
      toast("已关闭自动滚动");
    }
  }

  function handleEscape() {
    if (commandPaletteModal && !commandPaletteModal.hidden) {
      closeCommandPalette();
      return true;
    }
    if (shortcutsModal && !shortcutsModal.hidden) {
      closeShortcutsModal();
      return true;
    }
    if (taskDeleteConfirmModal && !taskDeleteConfirmModal.hidden) {
      hideTaskDeleteConfirm();
      return true;
    }
    if (dangerConfirmModal && !dangerConfirmModal.hidden) {
      dangerAction(false);
      return true;
    }
    if (rawModal && !rawModal.hidden) {
      closeRawViewer();
      return true;
    }
    if (mapReportModal && !mapReportModal.hidden) {
      mapReportModal.hidden = true;
      return true;
    }
    if (state.browser.designMode) {
      browserExitDesignMode();
      return true;
    }
    return false;
  }

  function desktopShortcutKeydown(event) {
    var key = event.key || "";
    var lower = key.toLowerCase();
    var mod = event.ctrlKey || event.metaKey;
    var target = event.target || {};
    var tag = String(target.tagName || "").toUpperCase();
    var editable = tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || target.isContentEditable === true;

    if (mod && !event.shiftKey && !event.altKey && lower === "k") {
      event.preventDefault();
      openCommandPalette();
      return;
    }
    if (mod && key === "Enter") {
      if (state.palette.open) {
        return;
      }
      if (target === messageInput || (composer && composer.contains && composer.contains(target))) {
        event.preventDefault();
        sendMessage();
        return;
      }
    }
    if (mod && event.shiftKey && !event.altKey && lower === "s") {
      event.preventDefault();
      toggleAutoScroll();
      return;
    }
    if (mod && (key === "\\" || event.code === "Backslash")) {
      event.preventDefault();
      setSplitEnabled(!state.split.enabled);
      return;
    }
    if (mod && !event.shiftKey && !event.altKey && /^[1-9]$/.test(key)) {
      if (editable) {
        return;
      }
      var def = MAIN_TAB_DEFS[Number(key) - 1];
      if (def) {
        event.preventDefault();
        switchMainTab(def.view);
      }
      return;
    }
    if (key === "Escape") {
      if (handleEscape()) {
        event.preventDefault();
      }
    }
  }

  // ---------- 语音输入 ----------

  function getSpeechRecognitionCtor() {
    if (typeof window === "undefined") { return null; }
    return window.SpeechRecognition || window.webkitSpeechRecognition || null;
  }

  function updateVoiceMicButton() {
    if (!voiceMicBtn) { return; }
    var listening = !!state.speech.mode;
    voiceMicBtn.disabled = !!state.speech.busy;
    voiceMicBtn.classList.toggle("is-listening", listening);
    voiceMicBtn.setAttribute("aria-pressed", listening ? "true" : "false");
    if (listening) {
      voiceMicBtn.textContent = "正在听…";
    } else if (state.speech.busy) {
      voiceMicBtn.textContent = "识别中…";
    } else {
      voiceMicBtn.textContent = "语音";
    }
  }

  function showVoiceMessage(text) {
    if (!voiceMessage) { return; }
    var msg = String(text || "");
    voiceMessage.textContent = msg;
    voiceMessage.hidden = !msg;
  }

  function insertVoiceText(text) {
    var value = String(text || "").trim();
    if (!value) { return; }
    var current = messageInput.value || "";
    if (current && !/\s$/.test(current)) {
      current += " ";
    }
    messageInput.value = current + value;
    messageInput.dispatchEvent(new Event("input"));
    messageInput.focus();
    try {
      messageInput.setSelectionRange(messageInput.value.length, messageInput.value.length);
    } catch (e) {
      /* 某些浏览器不支持，忽略 */
    }
  }

  function cleanupSpeechStream() {
    var stream = state.speech.stream;
    state.speech.stream = null;
    if (stream && typeof stream.getTracks === "function") {
      try {
        var tracks = stream.getTracks();
        for (var i = 0; i < tracks.length; i += 1) {
          tracks[i].stop();
        }
      } catch (e) {
        /* 忽略清理错误 */
      }
    }
  }

  function stopSpeechAll() {
    var sp = state.speech;
    if (sp.recognition) {
      var rec = sp.recognition;
      sp.recognition = null;
      try {
        rec.onresult = null;
        rec.onerror = null;
        rec.onend = null;
        rec.stop();
      } catch (e) {
        /* 忽略 */
      }
    }
    if (sp.recorder) {
      var recorder = sp.recorder;
      sp.abortRecorder = true;
      sp.recorder = null;
      try {
        if (recorder.state !== "inactive") {
          recorder.stop();
        }
      } catch (e) {
        /* 忽略 */
      }
    }
    cleanupSpeechStream();
    sp.mode = "";
    sp.chunks = [];
    updateVoiceMicButton();
  }

  function startBrowserSpeech(RecCtor) {
    var sp = state.speech;
    try {
      var rec = new RecCtor();
      rec.lang = "zh-CN";
      rec.interimResults = false;
      rec.continuous = false;
      rec.onresult = function (event) {
        var text = "";
        for (var i = event.resultIndex || 0; i < event.results.length; i += 1) {
          var piece = event.results[i] && event.results[i][0] ? event.results[i][0].transcript : "";
          text += piece || "";
        }
        text = text.trim();
        if (text) {
          insertVoiceText(text);
          toast("语音输入完成，内容已放进输入框");
        }
      };
      rec.onerror = function (ev) {
        var code = ev && ev.error ? ev.error : "";
        var msg = code === "not-allowed" || code === "service-not-allowed"
          ? "麦克风权限被拒绝，请在浏览器里允许使用麦克风"
          : "语音识别失败，请再试一次";
        showVoiceMessage(msg);
        toast(msg);
        if (sp.recognition === rec) {
          sp.recognition = null;
          sp.mode = "";
          updateVoiceMicButton();
        }
      };
      rec.onend = function () {
        if (sp.recognition === rec) {
          sp.recognition = null;
          sp.mode = "";
          updateVoiceMicButton();
        }
      };
      sp.mode = "browser";
      sp.recognition = rec;
      updateVoiceMicButton();
      rec.start();
    } catch (err) {
      sp.mode = "";
      sp.recognition = null;
      updateVoiceMicButton();
      var msg = "语音识别启动失败：" + (err && err.message ? err.message : "未知错误");
      showVoiceMessage(msg);
      toast(msg);
    }
  }

  function transcribeVoiceBlob(blob) {
    var sp = state.speech;
    sp.busy = true;
    updateVoiceMicButton();
    var reader = new FileReader();
    reader.onload = function () {
      var result = String(reader.result || "");
      var comma = result.indexOf(",");
      var b64 = comma >= 0 ? result.slice(comma + 1) : result;
      apiJson("/api/voice/transcribe", "POST", {
        audio_base64: b64,
        filename: "voice.webm"
      }).then(function (data) {
        sp.busy = false;
        updateVoiceMicButton();
        if (data && data.ok && data.text) {
          insertVoiceText(String(data.text));
          showVoiceMessage("");
          toast("语音输入完成，内容已放进输入框");
        } else {
          var msg = (data && data.message) || "没有识别出文字，请再试一次";
          showVoiceMessage(msg);
          toast(msg);
        }
      }, function (err) {
        sp.busy = false;
        updateVoiceMicButton();
        var msg = err && err.message ? err.message : "语音转写失败";
        showVoiceMessage(msg);
        toast(msg);
      });
    };
    reader.onerror = function () {
      sp.busy = false;
      updateVoiceMicButton();
      showVoiceMessage("读取录音失败，请再试一次");
    };
    reader.readAsDataURL(blob);
  }

  function startVoiceRecorder() {
    var sp = state.speech;
    if (!navigator.mediaDevices || typeof navigator.mediaDevices.getUserMedia !== "function" ||
        typeof MediaRecorder === "undefined") {
      var noMsg = "当前浏览器不支持录音，请用输入法里的语音输入";
      showVoiceMessage(noMsg);
      toast(noMsg);
      return;
    }
    showVoiceMessage("");
    navigator.mediaDevices.getUserMedia({ audio: true }).then(function (stream) {
      sp.stream = stream;
      sp.chunks = [];
      sp.abortRecorder = false;
      var options = {};
      try {
        if (typeof MediaRecorder.isTypeSupported === "function" &&
            MediaRecorder.isTypeSupported("audio/webm")) {
          options.mimeType = "audio/webm";
        }
      } catch (e) {
        /* 忽略 */
      }
      var recorder = null;
      try {
        recorder = options.mimeType ? new MediaRecorder(stream, options) : new MediaRecorder(stream);
      } catch (e) {
        recorder = null;
      }
      if (!recorder) {
        cleanupSpeechStream();
        showVoiceMessage("当前浏览器不支持录音");
        return;
      }
      sp.recorder = recorder;
      recorder.ondataavailable = function (ev) {
        if (ev.data && ev.data.size) {
          sp.chunks.push(ev.data);
        }
      };
      recorder.onstop = function () {
        var chunks = sp.chunks.slice();
        var mime = recorder.mimeType || "audio/webm";
        var aborted = sp.abortRecorder;
        sp.recorder = null;
        sp.abortRecorder = false;
        sp.chunks = [];
        sp.mode = "";
        cleanupSpeechStream();
        updateVoiceMicButton();
        if (aborted) {
          return;
        }
        var blob = new Blob(chunks, { type: mime });
        if (!blob.size) {
          showVoiceMessage("没有录到声音，请再试一次");
          return;
        }
        if (blob.size > 10 * 1024 * 1024) {
          showVoiceMessage("录音太大，最大 10MB");
          return;
        }
        transcribeVoiceBlob(blob);
      };
      recorder.onerror = function () {
        sp.abortRecorder = true;
        stopSpeechAll();
        var msg = "录音失败，请检查麦克风权限";
        showVoiceMessage(msg);
        toast(msg);
      };
      sp.mode = "recorder";
      updateVoiceMicButton();
      recorder.start();
    }).catch(function (err) {
      sp.mode = "";
      updateVoiceMicButton();
      var msg = err && err.name === "NotAllowedError"
        ? "麦克风权限被拒绝，请在系统或浏览器里允许使用麦克风"
        : ("无法打开麦克风：" + (err && err.message ? err.message : "未知错误"));
      showVoiceMessage(msg);
      toast(msg);
    });
  }

  function stopVoiceInput() {
    var sp = state.speech;
    if (sp.mode === "browser") {
      stopSpeechAll();
      return;
    }
    if (sp.mode === "recorder" && sp.recorder) {
      sp.mode = "";
      updateVoiceMicButton();
      try {
        sp.recorder.stop();
      } catch (e) {
        stopSpeechAll();
      }
      return;
    }
    stopSpeechAll();
  }

  function toggleVoiceInput() {
    var sp = state.speech;
    if (sp.mode) {
      stopVoiceInput();
      return;
    }
    if (sp.busy) {
      toast("正在识别语音，请稍等");
      return;
    }
    showVoiceMessage("");
    var RecCtor = getSpeechRecognitionCtor();
    if (RecCtor) {
      startBrowserSpeech(RecCtor);
    } else {
      startVoiceRecorder();
    }
  }

  // ---------- 手机（安卓模拟器） ----------

  function viewVisibleSomewhere(view) {
    if (state.split.enabled && workspace.classList.contains("is-split")) {
      return state.split.left === view || state.split.right === view;
    }
    return state.view === view;
  }

  function phoneOnShow() {
    if (!panelPhone) { return; }
    renderPhonePage();
    if (!state.phone.devices.length && !state.phone.loadingDevices) {
      loadPhoneDevices();
    } else {
      state.phone.lastAt = 0;
      phonePollTick();
    }
  }

  function renderPhonePage() {
    if (phoneStatus) {
      if (state.phone.loadingDevices) {
        phoneStatus.textContent = "正在检测 adb…";
      } else if (!state.phone.ok) {
        phoneStatus.textContent = state.phone.message || "没找到 adb，请装 Android 平台工具（platform-tools）并把路径填到设置里";
      } else {
        phoneStatus.textContent = state.phone.message || ("找到 " + state.phone.devices.length + " 台设备");
      }
    }
    if (phoneDeviceSelect) {
      phoneDeviceSelect.textContent = "";
      var placeholder = makeEl("option", "", state.phone.devices.length ? "请选择设备" : "（还没有设备）");
      placeholder.value = "";
      phoneDeviceSelect.appendChild(placeholder);
      for (var i = 0; i < state.phone.devices.length; i += 1) {
        var dev = state.phone.devices[i];
        var opt = makeEl("option", "", dev.serial + " · " + (dev.status_label || dev.state || "未知"));
        opt.value = dev.serial;
        phoneDeviceSelect.appendChild(opt);
      }
      phoneDeviceSelect.value = state.phone.serial || "";
      phoneDeviceSelect.disabled = !state.phone.devices.length;
    }
    if (phoneEmulators) {
      if (!state.phone.ok) {
        phoneEmulators.textContent = "可用模拟器：找到 adb 后再检测";
      } else if (state.phone.emulators && state.phone.emulators.length) {
        phoneEmulators.textContent = "可用模拟器：" + state.phone.emulators.join("、");
      } else {
        phoneEmulators.textContent = "可用模拟器：无（装了 emulator 才会列出）";
      }
    }
    if (phonePauseBtn) {
      phonePauseBtn.textContent = state.phone.paused ? "继续画面" : "暂停画面";
      phonePauseBtn.setAttribute("aria-pressed", state.phone.paused ? "true" : "false");
    }
    var hasSerial = !!state.phone.serial;
    var keyBtns = [phoneKeyBackBtn, phoneKeyHomeBtn, phoneKeyAppSwitchBtn];
    for (var k = 0; k < keyBtns.length; k += 1) {
      if (keyBtns[k]) {
        keyBtns[k].disabled = !hasSerial;
      }
    }
    if (phoneScreenEmpty) {
      if (!hasSerial) {
        phoneScreenEmpty.hidden = false;
        phoneScreenEmpty.textContent = state.phone.ok
          ? "没有可用设备，请先启动安卓模拟器或连接手机。"
          : (state.phone.message || "没找到 adb，请装 Android 平台工具（platform-tools）并把路径填到设置里");
      } else if (!state.phone.screenUrl) {
        phoneScreenEmpty.hidden = false;
        phoneScreenEmpty.textContent = state.phone.lastError || "正在加载画面…点画面就是点手机。";
      } else {
        phoneScreenEmpty.hidden = true;
      }
    }
    if (phoneScreenImg) {
      phoneScreenImg.hidden = !hasSerial || !state.phone.screenUrl;
    }
  }

  function loadPhoneDevices() {
    if (state.phone.loadingDevices) {
      return Promise.resolve();
    }
    state.phone.loadingDevices = true;
    renderPhonePage();
    return api("/api/android/devices").then(function (data) {
      state.phone.loadingDevices = false;
      state.phone.ok = !!(data && data.ok);
      state.phone.message = (data && data.message) || "";
      state.phone.adbPath = (data && data.adb_path) || "";
      state.phone.devices = data && Array.isArray(data.devices) ? data.devices : [];
      state.phone.emulators = data && Array.isArray(data.emulators)
        ? data.emulators
        : (data && Array.isArray(data.avds) ? data.avds : []);
      if (state.phone.ok) {
        var found = false;
        for (var i = 0; i < state.phone.devices.length; i += 1) {
          if (state.phone.devices[i].serial === state.phone.serial) {
            found = true;
            break;
          }
        }
        if (!found) {
          state.phone.serial = state.phone.devices.length ? state.phone.devices[0].serial : "";
        }
      } else {
        state.phone.serial = "";
        state.phone.screenUrl = "";
      }
      renderPhonePage();
      if (state.phone.serial) {
        state.phone.lastAt = 0;
        refreshPhoneScreen();
      }
    }).catch(function (err) {
      state.phone.loadingDevices = false;
      state.phone.ok = false;
      state.phone.message = "加载安卓设备失败：" + (err && err.message ? err.message : "网络错误");
      state.phone.devices = [];
      state.phone.emulators = [];
      state.phone.serial = "";
      renderPhonePage();
    });
  }

  function refreshPhoneScreen() {
    var ph = state.phone;
    if (!ph.serial || ph.busy) {
      return;
    }
    var serial = ph.serial;
    ph.busy = true;
    ph.lastAt = Date.now();
    if (typeof window.fetch !== "function") {
      ph.busy = false;
      return;
    }
    window.fetch("/api/android/screen?serial=" + encodeURIComponent(serial), { cache: "no-store" })
      .then(function (res) {
        if (!res.ok) {
          return res.text().then(function (text) {
            var data = {};
            try { data = JSON.parse(text); } catch (e) { data = {}; }
            throw new Error((data && data.error) || ("截屏失败（" + res.status + "）"));
          });
        }
        return res.blob();
      })
      .then(function (blob) {
        ph.busy = false;
        if (ph.serial !== serial) {
          return;
        }
        var url = URL.createObjectURL(blob);
        if (ph.screenUrl) {
          try { URL.revokeObjectURL(ph.screenUrl); } catch (e) { /* 忽略 */ }
        }
        ph.screenUrl = url;
        ph.lastError = "";
        if (phoneScreenImg) {
          phoneScreenImg.hidden = false;
          phoneScreenImg.src = url;
        }
        if (phoneScreenEmpty) {
          phoneScreenEmpty.hidden = true;
        }
      })
      .catch(function (err) {
        ph.busy = false;
        if (ph.serial !== serial) {
          return;
        }
        ph.lastError = err && err.message ? err.message : "截屏失败";
        renderPhonePage();
      });
  }

  function phonePollTick() {
    var ph = state.phone;
    if (!viewVisibleSomewhere("phone")) {
      return;
    }
    if (ph.paused || !ph.serial || ph.busy) {
      return;
    }
    if (Date.now() - ph.lastAt < 900) {
      return;
    }
    refreshPhoneScreen();
  }

  function phoneSendKey(keyName) {
    if (!state.phone.serial) {
      toast("请先选择安卓设备");
      return;
    }
    apiJson("/api/android/key", "POST", {
      serial: state.phone.serial,
      key: keyName
    }).then(function (data) {
      toast((data && data.message) || "已发送按键");
      state.phone.lastAt = 0;
    }).catch(function (err) {
      toast("发送按键失败：" + (err && err.message ? err.message : "网络错误"));
    });
  }

  function phoneScreenClick(event) {
    if (!state.phone.serial || !phoneScreenImg) {
      return;
    }
    if (!phoneScreenImg.naturalWidth || !phoneScreenImg.naturalHeight) {
      return;
    }
    var rect = phoneScreenImg.getBoundingClientRect();
    if (!rect.width || !rect.height) {
      return;
    }
    var x = Math.round((event.clientX - rect.left) * phoneScreenImg.naturalWidth / rect.width);
    var y = Math.round((event.clientY - rect.top) * phoneScreenImg.naturalHeight / rect.height);
    if (x < 0 || y < 0 || x >= phoneScreenImg.naturalWidth || y >= phoneScreenImg.naturalHeight) {
      return;
    }
    apiJson("/api/android/tap", "POST", {
      serial: state.phone.serial,
      x: x,
      y: y
    }).then(function (data) {
      toast((data && data.message) || ("已点击 (" + x + ", " + y + ")"));
      state.phone.lastAt = 0;
    }).catch(function (err) {
      toast("点击失败：" + (err && err.message ? err.message : "网络错误"));
    });
  }

  // ---------- 电脑操作与高危命令确认 ----------

  function computerOnShow() {
    if (!panelComputer) { return; }
    renderComputerPage();
    loadComputerStatus();
  }

  function computerPollTick() {
    if (!viewVisibleSomewhere("computer") || state.computer.loading) {
      return;
    }
    if (Date.now() - state.computer.lastAt < 900) {
      return;
    }
    loadComputerStatus(true);
  }

  function loadComputerStatus(silent, taskId) {
    var comp = state.computer;
    if (comp.loading) {
      return Promise.resolve();
    }
    comp.loading = true;
    comp.lastAt = Date.now();
    var tid = taskId !== undefined ? taskId : comp.selectedId;
    var url = "/api/computer/status" + (tid ? "?task_id=" + encodeURIComponent(tid) : "");
    return api(url).then(function (data) {
      comp.loading = false;
      comp.tasks = Array.isArray(data.tasks) ? data.tasks : [];
      comp.confirmEnabled = data.confirm_enabled !== false;
      comp.patterns = Array.isArray(data.dangerous_patterns) ? data.dangerous_patterns : [];
      comp.pendingConfirm = data.pending_confirm || null;
      if (data.task && data.task.id) {
        comp.selectedId = data.task.id;
        comp.steps = Array.isArray(data.task.steps) ? data.task.steps : [];
      } else if (data.steps) {
        comp.steps = Array.isArray(data.steps) ? data.steps : [];
      } else {
        comp.steps = [];
      }
      if (computerHint && data.danger_confirm_hint) {
        computerHint.textContent = data.danger_confirm_hint;
      }
      renderComputerPage();
      var pc = comp.pendingConfirm;
      if (pc && pc.task_id) {
        showDangerConfirm(pc.task_id, pc.command || "", pc.title, pc.hint || pc.hint_text);
      }
    }).catch(function (err) {
      comp.loading = false;
      var msg = "加载电脑操作失败：" + (err && err.message ? err.message : "网络错误");
      if (computerStatus) {
        computerStatus.textContent = msg;
      }
      if (!silent) {
        toast(msg);
      }
    });
  }

  function computerActiveTask() {
    var comp = state.computer;
    if (comp.selectedId) {
      for (var i = 0; i < comp.tasks.length; i += 1) {
        if (comp.tasks[i].id === comp.selectedId && isTaskActive(comp.tasks[i].status)) {
          return comp.tasks[i];
        }
      }
    }
    for (var j = 0; j < comp.tasks.length; j += 1) {
      if (isTaskActive(comp.tasks[j].status)) {
        return comp.tasks[j];
      }
    }
    if (state.task && isTaskActive(state.task.status)) {
      return state.task;
    }
    return null;
  }

  function renderComputerPage() {
    if (!panelComputer) { return; }
    var comp = state.computer;
    comp.confirmEnabled = comp.confirmEnabled !== false;
    if (computerConfirmToggle) {
      computerConfirmToggle.checked = comp.confirmEnabled;
    }
    var waitingCount = 0;
    for (var w = 0; w < comp.tasks.length; w += 1) {
      if (comp.tasks[w].status === "waiting_confirm") {
        waitingCount += 1;
      }
    }
    if (computerStatus) {
      computerStatus.textContent = "高危确认：" + (comp.confirmEnabled ? "已开启" : "已关闭") +
        " · 最近任务 " + comp.tasks.length + " 个" +
        (waitingCount ? " · 等待确认 " + waitingCount + " 个" : "");
    }
    if (computerTaskList) {
      computerTaskList.textContent = "";
      if (!comp.tasks.length) {
        computerTaskList.appendChild(makeEl("div", "computer-empty", "还没有任务"));
      } else {
        for (var i = 0; i < comp.tasks.length; i += 1) {
          var t = comp.tasks[i];
          var btn = makeEl("button", "computer-task-item" + (t.id === comp.selectedId ? " is-selected" : ""));
          btn.type = "button";
          btn.dataset.taskId = t.id;
          btn.appendChild(makeEl("span", "computer-task-title", t.title || t.prompt || "未命名任务"));
          btn.appendChild(makeEl("span", "computer-task-status", t.status_label || taskStatusText(t.status)));
          computerTaskList.appendChild(btn);
        }
      }
    }
    if (computerSelectedTask) {
      var selected = null;
      for (var s = 0; s < comp.tasks.length; s += 1) {
        if (comp.tasks[s].id === comp.selectedId) {
          selected = comp.tasks[s];
          break;
        }
      }
      if (!selected && comp.tasks.length) {
        selected = comp.tasks[0];
      }
      if (selected) {
        computerSelectedTask.textContent = (selected.title || selected.prompt || "未命名任务") +
          " · " + (selected.status_label || taskStatusText(selected.status));
      } else {
        computerSelectedTask.textContent = "暂无任务";
      }
    }
    if (computerSteps) {
      computerSteps.textContent = "";
      if (!comp.steps.length) {
        computerSteps.appendChild(makeEl("li", "computer-step-empty", "这个任务还没有执行步骤"));
      } else {
        for (var k = 0; k < comp.steps.length; k += 1) {
          var step = comp.steps[k];
          var li = makeEl("li", "computer-step");
          var head = makeEl("div", "computer-step-head");
          head.appendChild(makeEl("span", "computer-step-time", step.time || ""));
          head.appendChild(makeEl("span", "computer-step-action", step.action || "步骤"));
          head.appendChild(makeEl("span", "computer-step-status " + (step.status === "waiting" ? "is-waiting" : ""), step.status_label || step.status || ""));
          li.appendChild(head);
          if (step.command) {
            li.appendChild(makeEl("div", "computer-step-command", String(step.command)));
          }
          if (step.output) {
            li.appendChild(makeEl("div", "computer-step-output", String(step.output).slice(0, 300)));
          }
          computerSteps.appendChild(li);
        }
      }
    }
    if (computerStopBtn) {
      computerStopBtn.disabled = !computerActiveTask();
    }
  }

  function refreshAfterTaskAction(tid) {
    loadTaskOverview();
    if (state.activeId) {
      loadMessages(state.activeId).catch(function () {});
    }
    if (tid) {
      refreshTask(tid);
    }
    if (viewVisibleSomewhere("computer")) {
      loadComputerStatus(true);
    }
  }

  function showDangerConfirm(taskId, command, title, hint) {
    // taskId 由服务端状态给出；命令原文不截断，整段放进确认框
    if (!dangerConfirmModal || !taskId) {
      return;
    }
    if (!dangerConfirmModal.hidden && state.danger.taskId === taskId) {
      if (command) {
        dangerConfirmCommand.textContent = String(command);
      }
      return;
    }
    state.danger.taskId = taskId;
    state.danger.command = String(command || "");
    state.danger.busy = false;
    if (dangerConfirmTitle) {
      dangerConfirmTitle.textContent = title || "高危命令确认";
    }
    if (dangerConfirmHint) {
      dangerConfirmHint.textContent = hint || "这个任务包含可能破坏文件或系统的命令，确认后才会真正执行。";
    }
    if (dangerConfirmCommand) {
      dangerConfirmCommand.textContent = String(command || "");
    }
    if (dangerConfirmOkBtn) {
      dangerConfirmOkBtn.disabled = false;
    }
    if (dangerConfirmCancelBtn) {
      dangerConfirmCancelBtn.disabled = false;
    }
    dangerConfirmModal.hidden = false;
  }

  function hideDangerModal() {
    if (dangerConfirmModal) {
      dangerConfirmModal.hidden = true;
    }
    state.danger.taskId = "";
    state.danger.command = "";
    state.danger.busy = false;
  }

  function checkDangerFromTask(task) {
    if (!task) {
      return;
    }
    var meta = task.meta && typeof task.meta === "object" ? task.meta : {};
    var pending = meta.pending_confirm && typeof meta.pending_confirm === "object" ? meta.pending_confirm : null;
    if (task.status === "waiting_confirm") {
      var command = pending && pending.command ? pending.command : (task.prompt || "");
      showDangerConfirm(
        task.id,
        command,
        pending ? pending.title : "",
        pending ? pending.hint : ""
      );
    } else if (dangerConfirmModal && !dangerConfirmModal.hidden && state.danger.taskId === task.id) {
      hideDangerModal();
    }
  }

  function checkDangerFromOverview() {
    var tasks = state.overviewTasks || [];
    for (var i = 0; i < tasks.length; i += 1) {
      var t = tasks[i];
      if (t && t.status === "waiting_confirm") {
        var meta = t.meta && typeof t.meta === "object" ? t.meta : {};
        var pending = meta.pending_confirm && typeof meta.pending_confirm === "object" ? meta.pending_confirm : null;
        showDangerConfirm(
          t.id,
          pending && pending.command ? pending.command : (t.prompt || ""),
          pending ? pending.title : "",
          pending ? pending.hint : ""
        );
        return;
      }
    }
  }

  function dangerAction(ok) {
    if (!state.danger.taskId || state.danger.busy) {
      return;
    }
    var tid = state.danger.taskId;
    state.danger.busy = true;
    if (dangerConfirmOkBtn) { dangerConfirmOkBtn.disabled = true; }
    if (dangerConfirmCancelBtn) { dangerConfirmCancelBtn.disabled = true; }
    apiJson("/api/tasks/" + encodeURIComponent(tid) + (ok ? "/confirm" : "/reject"), "POST", {})
      .then(function (data) {
        hideDangerModal();
        toast(ok ? "已确认执行" : "已取消高危命令");
        if (data && data.task && state.task && state.task.id === tid) {
          state.task = data.task;
          renderTask();
        }
        refreshAfterTaskAction(tid);
      })
      .catch(function (err) {
        state.danger.busy = false;
        if (dangerConfirmOkBtn) { dangerConfirmOkBtn.disabled = false; }
        if (dangerConfirmCancelBtn) { dangerConfirmCancelBtn.disabled = false; }
        toast((ok ? "确认失败：" : "取消失败：") + (err && err.message ? err.message : "网络错误"));
        refreshAfterTaskAction(tid);
      });
  }

  function stopComputerTask() {
    var active = computerActiveTask();
    if (!active) {
      toast("当前没有可停止的任务");
      return;
    }
    apiJson("/api/tasks/" + encodeURIComponent(active.id) + "/stop", "POST", {}).then(function (data) {
      toast("已停止当前任务");
      if (state.task && state.task.id === active.id && data && data.task) {
        state.task = data.task;
        renderTask();
      }
      refreshAfterTaskAction(active.id);
    }).catch(function (err) {
      toast("停止失败：" + (err && err.message ? err.message : "网络错误"));
    });
  }

  function desktop2BindEvents() {
    if (splitToggleBtn) {
      splitToggleBtn.addEventListener("click", function () {
        setSplitEnabled(!state.split.enabled);
      });
    }
    if (themeToggleBtn) {
      themeToggleBtn.addEventListener("click", toggleTheme);
    }
    if (themeSettingsBtn) {
      themeSettingsBtn.addEventListener("click", toggleTheme);
    }
    if (shortcutsBtn) {
      shortcutsBtn.addEventListener("click", openShortcutsModal);
    }
    if (shortcutsCloseBtn) {
      shortcutsCloseBtn.addEventListener("click", closeShortcutsModal);
    }
    if (shortcutsModal) {
      shortcutsModal.addEventListener("click", function (event) {
        if (event.target === shortcutsModal) {
          closeShortcutsModal();
        }
      });
    }
    if (commandPaletteModal) {
      commandPaletteModal.addEventListener("click", function (event) {
        if (event.target === commandPaletteModal) {
          closeCommandPalette();
        }
      });
    }
    if (commandPaletteInput) {
      commandPaletteInput.addEventListener("input", function () {
        state.palette.activeIndex = 0;
        renderPalette(commandPaletteInput.value);
      });
      commandPaletteInput.addEventListener("keydown", function (event) {
        if (event.key === "ArrowDown") {
          event.preventDefault();
          if (state.palette.items.length) {
            state.palette.activeIndex = (state.palette.activeIndex + 1) % state.palette.items.length;
            renderPalette(commandPaletteInput.value);
          }
        } else if (event.key === "ArrowUp") {
          event.preventDefault();
          if (state.palette.items.length) {
            state.palette.activeIndex = (state.palette.activeIndex - 1 + state.palette.items.length) % state.palette.items.length;
            renderPalette(commandPaletteInput.value);
          }
        } else if (event.key === "Enter") {
          event.preventDefault();
          var item = state.palette.items[state.palette.activeIndex];
          if (item) {
            executePaletteAction(item.id);
          }
        } else if (event.key === "Escape") {
          event.preventDefault();
          event.stopPropagation();
          closeCommandPalette();
        }
      });
    }
    if (commandPaletteList) {
      commandPaletteList.addEventListener("click", function (event) {
        var btn = event.target.closest("[data-palette-id]");
        if (btn) {
          executePaletteAction(btn.dataset.paletteId);
        }
      });
    }
    if (splitTabsLeft) {
      splitTabsLeft.addEventListener("click", function (event) {
        var btn = event.target.closest(".split-tab");
        if (btn) {
          splitSetView("left", btn.dataset.view);
        }
      });
    }
    if (splitTabsRight) {
      splitTabsRight.addEventListener("click", function (event) {
        var btn = event.target.closest(".split-tab");
        if (btn) {
          splitSetView("right", btn.dataset.view);
        }
      });
    }
    if (splitDivider) {
      splitDivider.addEventListener("pointerdown", splitDividerDown);
    }
    if (voiceMicBtn) {
      voiceMicBtn.addEventListener("click", toggleVoiceInput);
    }
    if (phoneOpenBtn) {
      phoneOpenBtn.addEventListener("click", function () {
        if (state.view === "phone") {
          setView("chat");
        } else {
          setView("phone");
        }
      });
    }
    if (phoneBackBtn) {
      phoneBackBtn.addEventListener("click", function () { setView("chat"); });
    }
    if (phoneRefreshBtn) {
      phoneRefreshBtn.addEventListener("click", function () { loadPhoneDevices(); });
    }
    if (phoneDeviceSelect) {
      phoneDeviceSelect.addEventListener("change", function () {
        state.phone.serial = phoneDeviceSelect.value || "";
        state.phone.screenUrl = "";
        state.phone.lastError = "";
        state.phone.lastAt = 0;
        renderPhonePage();
        if (state.phone.serial) {
          refreshPhoneScreen();
        }
      });
    }
    if (phonePauseBtn) {
      phonePauseBtn.addEventListener("click", function () {
        state.phone.paused = !state.phone.paused;
        if (!state.phone.paused) {
          state.phone.lastAt = 0;
        }
        renderPhonePage();
        phonePollTick();
      });
    }
    if (phoneScreenImg) {
      phoneScreenImg.addEventListener("click", phoneScreenClick);
    }
    if (phoneKeyBackBtn) {
      phoneKeyBackBtn.addEventListener("click", function () { phoneSendKey("back"); });
    }
    if (phoneKeyHomeBtn) {
      phoneKeyHomeBtn.addEventListener("click", function () { phoneSendKey("home"); });
    }
    if (phoneKeyAppSwitchBtn) {
      phoneKeyAppSwitchBtn.addEventListener("click", function () { phoneSendKey("appswitch"); });
    }
    if (computerOpenBtn) {
      computerOpenBtn.addEventListener("click", function () {
        if (state.view === "computer") {
          setView("chat");
        } else {
          setView("computer");
        }
      });
    }
    if (computerBackBtn) {
      computerBackBtn.addEventListener("click", function () { setView("chat"); });
    }
    if (computerRefreshBtn) {
      computerRefreshBtn.addEventListener("click", function () { loadComputerStatus(false); });
    }
    if (computerStopBtn) {
      computerStopBtn.addEventListener("click", stopComputerTask);
    }
    if (computerConfirmToggle) {
      computerConfirmToggle.addEventListener("change", function () {
        var wanted = !!computerConfirmToggle.checked;
        apiJson("/api/computer/setting", "POST", { confirm_dangerous: wanted }).then(function (data) {
          state.computer.confirmEnabled = !!(data && data.confirm_enabled);
          computerConfirmToggle.checked = state.computer.confirmEnabled;
          toast((data && data.message) || (state.computer.confirmEnabled ? "已开启高危命令确认" : "已关闭高危命令确认"));
        }).catch(function (err) {
          computerConfirmToggle.checked = !wanted;
          toast("保存失败：" + (err && err.message ? err.message : "网络错误"));
        });
      });
    }
    if (computerTaskList) {
      computerTaskList.addEventListener("click", function (event) {
        var btn = event.target.closest("[data-task-id]");
        if (!btn) {
          return;
        }
        state.computer.selectedId = btn.dataset.taskId || "";
        state.computer.steps = [];
        loadComputerStatus(false, state.computer.selectedId);
      });
    }
    if (dangerConfirmOkBtn) {
      dangerConfirmOkBtn.addEventListener("click", function () { dangerAction(true); });
    }
    if (dangerConfirmCancelBtn) {
      dangerConfirmCancelBtn.addEventListener("click", function () { dangerAction(false); });
    }
    document.addEventListener("keydown", desktopShortcutKeydown);
  }

  // ---------- T20 首次向导 ----------

  var WIZARD_PROVIDER_DEFAULTS = {
    deepseek: { base_url: "https://api.deepseek.com/anthropic", model: "deepseek-v4-flash" },
    kimi: { base_url: "https://api.moonshot.cn/v1", model: "kimi-latest" },
    qwen: { base_url: "https://dashscope.aliyuncs.com/compatible-mode/v1", model: "qwen-max" },
    custom: { base_url: "", model: "" }
  };
  var wizardState = {
    data: null,
    step: 1,
    detected: null,
    selectedCli: "",
    providerFilled: false,
    browsePath: "",
    browseParent: ""
  };

  function setWizardResult(el, text, kind) {
    if (!el) {
      return;
    }
    el.textContent = text || "";
    el.className = "wizard-result";
    if (kind === "ok") {
      el.classList.add("is-ok");
    } else if (kind === "error") {
      el.classList.add("is-error");
    }
  }

  function renderWizardProgress() {
    if (!wizardProgress) {
      return;
    }
    wizardProgress.textContent = "";
    for (var i = 1; i <= 4; i += 1) {
      var dot = makeEl("span", "wizard-dot", String(i));
      if (i === wizardState.step) {
        dot.classList.add("is-current");
      } else if (i < wizardState.step) {
        dot.classList.add("is-done");
      }
      wizardProgress.appendChild(dot);
    }
  }

  function wizardApplyProviderDefaults(pid) {
    var preset = WIZARD_PROVIDER_DEFAULTS[pid] || WIZARD_PROVIDER_DEFAULTS.custom;
    if (wizardBaseUrl) {
      wizardBaseUrl.value = preset.base_url;
    }
    if (wizardModel) {
      wizardModel.value = preset.model;
    }
  }

  function wizardFillProvider(refresh) {
    var data = wizardState.data || {};
    if (!refresh && wizardState.providerFilled) {
      return;
    }
    var pid = String(data.provider || "deepseek").toLowerCase();
    if (!WIZARD_PROVIDER_DEFAULTS[pid]) {
      pid = "deepseek";
    }
    if (wizardProviderSelect) {
      wizardProviderSelect.value = pid;
    }
    if (wizardBaseUrl) {
      wizardBaseUrl.value = data.base_url || (WIZARD_PROVIDER_DEFAULTS[pid] || {}).base_url || "";
    }
    if (wizardModel) {
      wizardModel.value = data.model || (WIZARD_PROVIDER_DEFAULTS[pid] || {}).model || "";
    }
    if (wizardKeyMasked) {
      wizardKeyMasked.textContent = data.has_key
        ? ("已保存的 Key：" + (data.key_masked || "（已设置）") + "（重新输入会覆盖）")
        : "还没有保存 Key";
    }
    wizardState.providerFilled = true;
  }

  function renderWizardSummary() {
    var data = wizardState.data || {};
    var summary = data.summary || {};
    if (wizardSummaryDir) {
      wizardSummaryDir.textContent = summary.work_dir || data.work_dir || "（未填）";
    }
    if (wizardSummaryCli) {
      var cliText = "稍后配置";
      if (summary.cli) {
        cliText = summary.cli;
      } else if (data.cli) {
        cliText = data.cli;
      }
      wizardSummaryCli.textContent = cliText;
    }
    if (wizardSummaryProvider) {
      var providerLabel = summary.provider_label || data.provider_label || summary.provider || "deepseek";
      var modelText = summary.model || data.model || "";
      var keyText = summary.key_masked || data.key_masked || "（未设置）";
      wizardSummaryProvider.textContent = providerLabel + (modelText ? (" · " + modelText) : "") + " · Key " + keyText;
    }
  }

  function wizardShowStep(step) {
    var next = Math.min(4, Math.max(1, Number(step) || 1));
    wizardState.step = next;
    if (!wizardOverlay) {
      return;
    }
    var sections = wizardOverlay.querySelectorAll(".wizard-step");
    for (var i = 0; i < sections.length; i += 1) {
      sections[i].hidden = sections[i].dataset.wizardStep !== String(next);
    }
    renderWizardProgress();
    if (wizardPrevBtn) {
      wizardPrevBtn.disabled = next <= 1;
    }
    if (wizardNextBtn) {
      wizardNextBtn.textContent = next === 4 ? "开始用" : "下一步";
    }
    if (wizardStepText) {
      wizardStepText.textContent = "第 " + next + " 步 / 共 4 步";
    }
    if (next === 2) {
      loadWizardClis();
    }
    if (next === 3) {
      wizardFillProvider(false);
    }
    if (next === 4) {
      renderWizardSummary();
    }
  }

  function showWizard(data) {
    wizardState.data = data || {};
    wizardState.step = Math.min(4, Math.max(1, Number(data && data.step) || 1));
    wizardState.providerFilled = false;
    if (wizardDirInput && data && data.work_dir) {
      wizardDirInput.value = data.work_dir;
    }
    if (wizardOverlay) {
      wizardOverlay.hidden = false;
    }
    wizardShowStep(wizardState.step);
  }

  function loadWizardState() {
    if (!wizardOverlay) {
      return Promise.resolve(null);
    }
    return api("/api/wizard/state").then(function (data) {
      if (!data.done) {
        showWizard(data);
      } else {
        wizardOverlay.hidden = true;
      }
      return data;
    }, function () {
      return null;
    });
  }

  function renderWizardClis(items) {
    if (!wizardCliList) {
      return;
    }
    wizardCliList.textContent = "";
    var foundAny = false;
    (items || []).forEach(function (item) {
      var li = makeEl("li", "wizard-cli-item " + (item.found ? "is-found" : "is-missing"));
      var check = makeEl("span", "wizard-cli-check", item.found ? "✓" : "✗");
      li.appendChild(check);
      var main = makeEl("div", "wizard-cli-main");
      var head = makeEl("div", "wizard-cli-head");
      head.appendChild(makeEl("span", "wizard-cli-name", item.name + "（" + item.id + "）"));
      head.appendChild(makeEl("span", "wizard-cli-state", item.found ? ("绿色打勾 · 已找到 " + (item.path || "")) : "没找到"));
      main.appendChild(head);
      if (item.found) {
        foundAny = true;
        var pathLine = makeEl("div", "wizard-cli-hint", "可以直接用它来干活。");
        main.appendChild(pathLine);
      } else {
        var hintLine = makeEl("div", "wizard-cli-hint", (item.hint || "还没装。") + " 去哪装：");
        if (item.url) {
          var link = makeEl("a", "", item.url);
          link.href = item.url;
          link.target = "_blank";
          link.rel = "noopener noreferrer";
          hintLine.appendChild(link);
        }
        main.appendChild(hintLine);
      }
      var pick = makeEl("label", "wizard-cli-pick");
      var radio = document.createElement("input");
      radio.type = "radio";
      radio.name = "wizardCliPick";
      radio.value = item.id;
      radio.disabled = !item.found;
      radio.checked = !!item.found && wizardState.selectedCli === item.id;
      radio.addEventListener("change", function () {
        if (radio.checked) {
          wizardState.selectedCli = item.id;
          if (wizardCliLater) {
            wizardCliLater.checked = false;
          }
          setWizardResult(wizardCliResult, "已选择：" + item.name, "ok");
        }
      });
      pick.appendChild(radio);
      pick.appendChild(makeEl("span", "", item.found ? "选它" : "不可选"));
      main.appendChild(pick);
      li.appendChild(main);
      wizardCliList.appendChild(li);
    });
    if (!foundAny) {
      var empty = makeEl("li", "wizard-cli-item is-missing");
      empty.appendChild(makeEl("div", "wizard-cli-hint", "本机还没检测到可用工具，可以按上面的提示安装，或者勾选「稍后配置」。"));
      wizardCliList.appendChild(empty);
    }
    if (wizardState.selectedCli) {
      var radios = wizardCliList.querySelectorAll('input[name="wizardCliPick"]');
      for (var i = 0; i < radios.length; i += 1) {
        if (radios[i].value === wizardState.selectedCli && !radios[i].disabled) {
          radios[i].checked = true;
          if (wizardCliLater) {
            wizardCliLater.checked = false;
          }
        }
      }
    }
  }

  function loadWizardClis() {
    if (wizardCliResult) {
      setWizardResult(wizardCliResult, "正在检测本机工具…", "");
    }
    return apiJson("/api/wizard/detect-clis", "POST", {}).then(function (data) {
      wizardState.detected = data;
      renderWizardClis(data.items || data.clis || []);
      setWizardResult(wizardCliResult, data.message || "检测完成", "ok");
      return data;
    }, function (err) {
      setWizardResult(wizardCliResult, "检测失败：" + (err && err.message ? err.message : "网络错误"), "error");
    });
  }

  function loadWizardBrowse(path) {
    return apiJson("/api/wizard/browse", "POST", { path: path || "" }).then(function (data) {
      wizardState.browsePath = data.path || "";
      wizardState.browseParent = data.parent || "";
      if (wizardBrowsePath) {
        wizardBrowsePath.textContent = wizardState.browsePath;
      }
      if (wizardBrowseList) {
        wizardBrowseList.textContent = "";
        (data.dirs || []).forEach(function (dir) {
          var li = document.createElement("li");
          var btn = makeEl("button", "", "📁 " + dir.name);
          btn.type = "button";
          btn.addEventListener("click", function () {
            loadWizardBrowse(dir.path);
          });
          li.appendChild(btn);
          wizardBrowseList.appendChild(li);
        });
        if (!(data.dirs || []).length) {
          var empty = document.createElement("li");
          empty.appendChild(makeEl("div", "wizard-cli-hint", "这个目录下没有子文件夹，可以直接点「选这个目录」。"));
          wizardBrowseList.appendChild(empty);
        }
      }
      if (wizardBrowseUpBtn) {
        wizardBrowseUpBtn.disabled = !wizardState.browseParent;
      }
      return data;
    }, function (err) {
      setWizardResult(wizardDirResult, "读取目录失败：" + (err && err.message ? err.message : "网络错误"), "error");
    });
  }

  function wizardStep1Next() {
    var dir = wizardDirInput ? wizardDirInput.value.trim() : "";
    if (!dir) {
      setWizardResult(wizardDirResult, "请先填写项目目录", "error");
      return Promise.resolve();
    }
    return apiJson("/api/wizard/step", "POST", { step: 1, work_dir: dir }).then(function (data) {
      wizardState.data = data;
      setWizardResult(wizardDirResult, data.message || "工作目录已保存", "ok");
      toast("工作目录已保存");
      wizardShowStep(2);
    }, function (err) {
      setWizardResult(wizardDirResult, (err && err.message) || "保存失败", "error");
    });
  }

  function wizardStep2Next() {
    var payload = { step: 2 };
    if (wizardCliLater && wizardCliLater.checked) {
      payload.later = true;
    } else {
      var picked = wizardCliList ? wizardCliList.querySelector('input[name="wizardCliPick"]:checked') : null;
      if (!picked) {
        setWizardResult(wizardCliResult, "请选一个已装好的工具，或者勾选「稍后配置」", "error");
        return Promise.resolve();
      }
      payload.cli = picked.value;
    }
    return apiJson("/api/wizard/step", "POST", payload).then(function (data) {
      wizardState.data = data;
      setWizardResult(wizardCliResult, data.message || "已保存", "ok");
      wizardShowStep(3);
    }, function (err) {
      setWizardResult(wizardCliResult, (err && err.message) || "保存失败", "error");
    });
  }

  function wizardStep3Next() {
    var payload = {
      step: 3,
      provider: wizardProviderSelect ? wizardProviderSelect.value : "deepseek",
      base_url: wizardBaseUrl ? wizardBaseUrl.value.trim() : "",
      model: wizardModel ? wizardModel.value.trim() : "",
      api_key: wizardApiKey ? wizardApiKey.value.trim() : ""
    };
    return apiJson("/api/wizard/step", "POST", payload).then(function (data) {
      wizardState.data = data;
      wizardState.providerFilled = false;
      if (wizardApiKey) {
        wizardApiKey.value = "";
      }
      if (wizardKeyMasked) {
        wizardKeyMasked.textContent = data.has_key
          ? ("已保存的 Key：" + (data.key_masked || "（已设置）"))
          : "还没有保存 Key";
      }
      setWizardResult(wizardKeyResult, data.message || "已保存", "ok");
      wizardShowStep(4);
    }, function (err) {
      setWizardResult(wizardKeyResult, (err && err.message) || "保存失败", "error");
    });
  }

  function wizardStep4Finish() {
    return apiJson("/api/wizard/finish", "POST", {}).then(function (data) {
      wizardState.data = data;
      if (wizardOverlay) {
        wizardOverlay.hidden = true;
      }
      if (window.location && window.location.pathname === "/wizard" && window.history && window.history.replaceState) {
        window.history.replaceState(null, "", "/");
      }
      toast("全部就绪，开始使用");
      setView("chat");
    }, function (err) {
      setWizardResult(wizardFinishResult, (err && err.message) || "完成失败", "error");
    });
  }

  function wizardTestDir() {
    var dir = wizardDirInput ? wizardDirInput.value.trim() : "";
    setWizardResult(wizardDirResult, "正在测试目录…", "");
    return apiJson("/api/wizard/step", "POST", { step: 1, work_dir: dir, test: true }).then(function (data) {
      setWizardResult(wizardDirResult, data.message || "目录可用", "ok");
    }, function (err) {
      setWizardResult(wizardDirResult, (err && err.message) || "目录不可用", "error");
    });
  }

  function wizardTestKey() {
    var payload = {
      provider: wizardProviderSelect ? wizardProviderSelect.value : "deepseek",
      base_url: wizardBaseUrl ? wizardBaseUrl.value.trim() : "",
      model: wizardModel ? wizardModel.value.trim() : "",
      api_key: wizardApiKey ? wizardApiKey.value.trim() : ""
    };
    setWizardResult(wizardKeyResult, "正在发一个很小的请求测试连通…", "");
    return apiJson("/api/wizard/test-key", "POST", payload).then(function (data) {
      setWizardResult(wizardKeyResult, data.message || (data.ok ? "通了" : "不通"), data.ok ? "ok" : "error");
      if (data.ok && wizardKeyMasked) {
        wizardKeyMasked.textContent = "测试通过，下一步保存后会显示打码的 Key";
      }
    }, function (err) {
      setWizardResult(wizardKeyResult, (err && err.message) || "测试失败", "error");
    });
  }

  function refreshWizardSummary() {
    return api("/api/wizard/state").then(function (data) {
      wizardState.data = data;
      renderWizardSummary();
      setWizardResult(wizardFinishResult, "汇总已刷新", "ok");
    }, function (err) {
      setWizardResult(wizardFinishResult, "刷新失败：" + (err && err.message ? err.message : "网络错误"), "error");
    });
  }

  function bindWizardEvents() {
    if (wizardNextBtn) {
      wizardNextBtn.addEventListener("click", function () {
        if (wizardState.step === 1) {
          wizardStep1Next();
        } else if (wizardState.step === 2) {
          wizardStep2Next();
        } else if (wizardState.step === 3) {
          wizardStep3Next();
        } else {
          wizardStep4Finish();
        }
      });
    }
    if (wizardPrevBtn) {
      wizardPrevBtn.addEventListener("click", function () {
        if (wizardState.step > 1) {
          wizardShowStep(wizardState.step - 1);
        }
      });
    }
    if (wizardDirTestBtn) {
      wizardDirTestBtn.addEventListener("click", wizardTestDir);
    }
    if (wizardCliTestBtn) {
      wizardCliTestBtn.addEventListener("click", loadWizardClis);
    }
    if (wizardKeyTestBtn) {
      wizardKeyTestBtn.addEventListener("click", wizardTestKey);
    }
    if (wizardSummaryRefreshBtn) {
      wizardSummaryRefreshBtn.addEventListener("click", refreshWizardSummary);
    }
    if (wizardCliLater) {
      wizardCliLater.addEventListener("change", function () {
        if (wizardCliLater.checked) {
          wizardState.selectedCli = "";
          var radios = wizardCliList ? wizardCliList.querySelectorAll('input[name="wizardCliPick"]') : [];
          for (var i = 0; i < radios.length; i += 1) {
            radios[i].checked = false;
          }
          setWizardResult(wizardCliResult, "已选：稍后配置", "ok");
        }
      });
    }
    if (wizardProviderSelect) {
      wizardProviderSelect.addEventListener("change", function () {
        wizardApplyProviderDefaults(wizardProviderSelect.value);
        setWizardResult(wizardKeyResult, "", "");
      });
    }
    if (wizardBrowseBtn) {
      wizardBrowseBtn.addEventListener("click", function () {
        if (!wizardBrowsePanel) {
          return;
        }
        wizardBrowsePanel.hidden = false;
        var start = wizardDirInput ? wizardDirInput.value.trim() : "";
        loadWizardBrowse(start);
      });
    }
    if (wizardBrowseUpBtn) {
      wizardBrowseUpBtn.addEventListener("click", function () {
        if (wizardState.browseParent) {
          loadWizardBrowse(wizardState.browseParent);
        }
      });
    }
    if (wizardBrowsePickBtn) {
      wizardBrowsePickBtn.addEventListener("click", function () {
        if (wizardDirInput && wizardState.browsePath) {
          wizardDirInput.value = wizardState.browsePath;
          if (wizardBrowsePanel) {
            wizardBrowsePanel.hidden = true;
          }
          setWizardResult(wizardDirResult, "已选择：" + wizardState.browsePath, "ok");
        }
      });
    }
  }

  // ---------- T20 关于与升级检查 ----------

  function loadAbout() {
    api("/api/health").then(function (data) {
      if (data && data.version) {
        if (aboutVersion) {
          aboutVersion.textContent = "v" + data.version;
        }
        if (aboutVersionState) {
          aboutVersionState.textContent = "v" + data.version;
        }
      }
    }, function () {});
    api("/api/update/config").then(function (data) {
      if (updateUrlInput && document.activeElement !== updateUrlInput) {
        updateUrlInput.value = (data && data.url) || "";
      }
    }, function () {});
  }

  function saveUpdateUrl() {
    var url = updateUrlInput ? updateUrlInput.value.trim() : "";
    return apiJson("/api/update/config", "POST", { url: url }).then(function (data) {
      if (updateResult) {
        updateResult.textContent = data.message || "更新地址已保存";
        updateResult.className = "about-result is-ok";
      }
      if (updateDownloadLink) {
        updateDownloadLink.hidden = true;
      }
      toast("更新地址已保存");
    }, function (err) {
      if (updateResult) {
        updateResult.textContent = (err && err.message) || "保存失败";
        updateResult.className = "about-result is-error";
      }
    });
  }

  function checkUpdate() {
    if (updateResult) {
      updateResult.textContent = "正在检查更新…";
      updateResult.className = "about-result";
    }
    if (updateDownloadLink) {
      updateDownloadLink.hidden = true;
    }
    return api("/api/update/check").then(function (data) {
      if (data && data.current) {
        if (aboutVersion) {
          aboutVersion.textContent = "v" + data.current;
        }
        if (aboutVersionState) {
          aboutVersionState.textContent = "v" + data.current;
        }
      }
      if (updateResult) {
        var text = data.message || (data.has_update ? "发现新版本" : "已经是最新版本");
        if (data.has_update && data.notes) {
          text += "。更新说明：" + data.notes;
        }
        updateResult.textContent = text;
        updateResult.className = "about-result " + (data.has_update ? "is-ok" : "");
      }
      if (data && data.has_update) {
        if (updateDownloadLink) {
          if (data.url) {
            updateDownloadLink.href = data.url;
            updateDownloadLink.hidden = false;
          } else {
            updateDownloadLink.hidden = true;
          }
        }
      }
    }, function (err) {
      if (updateResult) {
        updateResult.textContent = "检查更新失败：" + (err && err.message ? err.message : "网络错误");
        updateResult.className = "about-result is-error";
      }
    });
  }

  function bindAboutEvents() {
    if (saveUpdateUrlBtn) {
      saveUpdateUrlBtn.addEventListener("click", saveUpdateUrl);
    }
    if (checkUpdateBtn) {
      checkUpdateBtn.addEventListener("click", checkUpdate);
    }
  }

  // ---------- T27 转换引擎状态 ----------

  function copyEngineCommand(text) {
    var done = function () {
      toast("已复制安装命令");
    };
    if (window.navigator && window.navigator.clipboard && window.navigator.clipboard.writeText) {
      window.navigator.clipboard.writeText(text).then(done, function () {
        fallbackCopyText(text, done);
      });
    } else {
      fallbackCopyText(text, done);
    }
  }

  function renderEngineRows(container, items) {
    if (!container) {
      return;
    }
    container.textContent = "";
    if (!items.length) {
      container.appendChild(makeEl("div", "engine-empty", "未获取到引擎状态"));
      return;
    }
    items.forEach(function (item) {
      var found = !!item.found;
      var row = makeEl("div", "engine-row" + (found ? "" : " is-missing"));
      row.appendChild(makeEl("span", "engine-mark", found ? "✓" : "✗"));
      var body = makeEl("div", "engine-body");
      var head = makeEl("div", "engine-head");
      head.appendChild(makeEl("span", "engine-name", item.name || item.display_name || item.id || "引擎"));
      head.appendChild(makeEl("span", "engine-version",
        found ? ("版本 " + (item.version || "未知")) : "未找到"));
      body.appendChild(head);
      if (found) {
        body.appendChild(makeEl("div", "engine-path", item.path || ""));
      } else {
        body.appendChild(makeEl("div", "engine-message",
          item.message || "没找到这个引擎，按下面命令安装后重启 agent router"));
        if (item.install_command) {
          var installRow = makeEl("div", "engine-install-row");
          var code = makeEl("code", "engine-install-code", item.install_command);
          var copyBtn = makeEl("button", "task-btn engine-copy-btn", "复制命令");
          copyBtn.type = "button";
          copyBtn.addEventListener("click", function () {
            copyEngineCommand(item.install_command);
          });
          installRow.appendChild(code);
          installRow.appendChild(copyBtn);
          body.appendChild(installRow);
        }
      }
      row.appendChild(body);
      container.appendChild(row);
    });
  }

  function renderEngines(data) {
    var items = (data && data.items) || [];
    if (engineStatusList) {
      renderEngineRows(engineStatusList, items);
    }
    if (convertEngineList) {
      renderEngineRows(convertEngineList, items);
    }
    if (!items.length) {
      if (enginesState) {
        enginesState.textContent = "未知";
      }
      if (convertEngineState) {
        convertEngineState.textContent = "未知";
      }
      return;
    }
    var foundCount = (data && typeof data.found_count === "number") ? data.found_count : 0;
    var missingCount = (data && typeof data.missing_count === "number") ? data.missing_count : 0;
    if (enginesState) {
      if (missingCount > 0) {
        enginesState.textContent = "已找到 " + foundCount + " 个，缺 " + missingCount + " 个";
      } else {
        enginesState.textContent = "全部已找到";
        enginesState.classList.add("is-on");
      }
    }
    if (convertEngineState) {
      if (missingCount > 0) {
        convertEngineState.textContent = "已找到 " + foundCount + " 个，缺 " + missingCount + " 个";
        convertEngineState.classList.remove("is-on");
      } else {
        convertEngineState.textContent = "全部已找到";
        convertEngineState.classList.add("is-on");
      }
    }
  }

  function loadEngines(force) {
    if (enginesState) {
      enginesState.textContent = "检测中…";
      enginesState.classList.remove("is-on");
    }
    if (convertEngineState) {
      convertEngineState.textContent = "检测中…";
      convertEngineState.classList.remove("is-on");
    }
    return api("/api/engines" + (force ? "?force=1" : "")).then(function (data) {
      renderEngines(data);
      return data;
    }, function (err) {
      var msg = "检测转换引擎失败：" + (err && err.message ? err.message : "网络错误");
      if (engineStatusList) {
        engineStatusList.textContent = "";
        engineStatusList.appendChild(makeEl("div", "engine-empty", msg));
      }
      if (convertEngineList) {
        convertEngineList.textContent = "";
        convertEngineList.appendChild(makeEl("div", "engine-empty", msg));
      }
      if (enginesState) {
        enginesState.textContent = "检测失败";
      }
      if (convertEngineState) {
        convertEngineState.textContent = "检测失败";
      }
    });
  }

  // ---------- T28 转换与 PDF 编辑 ----------

  function splitFileName(path) {
    var text = String(path || "");
    var idx = Math.max(text.lastIndexOf("/"), text.lastIndexOf("\\"));
    if (idx < 0) {
      return { dir: "", name: text };
    }
    var dir = text.slice(0, idx);
    if (!dir && text.charAt(0) === "/") {
      dir = "/";
    }
    if (/^[A-Za-z]:$/.test(dir)) {
      dir = dir + "\\";
    }
    return { dir: dir, name: text.slice(idx + 1) };
  }

  function basenameOf(path) {
    return splitFileName(path).name || "";
  }

  function dirnameOf(path) {
    return splitFileName(path).dir || "";
  }

  function extOfName(name) {
    var text = String(name || "");
    var idx = text.lastIndexOf(".");
    if (idx < 0) {
      return "";
    }
    return text.slice(idx + 1).toLowerCase();
  }

  function loadConvertFormats(force) {
    if (state.convert.formats && !force) {
      return Promise.resolve(state.convert.formats);
    }
    if (state.convert.formatsPromise) {
      return state.convert.formatsPromise;
    }
    state.convert.formatsPromise = api("/api/convert/formats").then(function (data) {
      state.convert.formats = data || {};
      state.convert.formatsPromise = null;
      return state.convert.formats;
    }, function (err) {
      state.convert.formatsPromise = null;
      throw err;
    });
    return state.convert.formatsPromise;
  }

  function convertCategoryLabelForExt(ext) {
    var data = state.convert.formats || {};
    var list = data.formats || data.categories || [];
    for (var i = 0; i < list.length; i += 1) {
      var exts = list[i].exts || [];
      if (exts.indexOf(ext) >= 0) {
        return list[i].label || "";
      }
    }
    return "";
  }

  function convertTargetsForFiles(files) {
    var data = state.convert.formats || {};
    var map = data.targets || data.targets_by_ext || {};
    var exts = [];
    (files || []).forEach(function (p) {
      var ext = extOfName(basenameOf(p));
      if (ext && exts.indexOf(ext) < 0) {
        exts.push(ext);
      }
    });
    if (!exts.length) {
      return [];
    }
    var result = [];
    var lists = exts.map(function (ext) {
      return Array.isArray(map[ext]) ? map[ext].slice() : [];
    });
    if (lists.length === 1) {
      result = lists[0];
    } else {
      lists[0].forEach(function (t) {
        var ok = true;
        for (var i = 1; i < lists.length; i += 1) {
          if (lists[i].indexOf(t) < 0) {
            ok = false;
            break;
          }
        }
        if (ok && result.indexOf(t) < 0) {
          result.push(t);
        }
      });
      if (!result.length) {
        lists.forEach(function (lst) {
          lst.forEach(function (t) {
            if (result.indexOf(t) < 0) {
              result.push(t);
            }
          });
        });
      }
    }
    return result;
  }

  function defaultTargetFor(targets, files) {
    var exts = [];
    (files || []).forEach(function (p) {
      var ext = extOfName(basenameOf(p));
      if (ext && exts.indexOf(ext) < 0) {
        exts.push(ext);
      }
    });
    var allPdf = exts.length > 0 && exts.every(function (e) { return e === "pdf"; });
    if (allPdf) {
      if (targets.indexOf("png") >= 0) { return "png"; }
      if (targets.indexOf("docx") >= 0) { return "docx"; }
    } else if (targets.indexOf("pdf") >= 0) {
      return "pdf";
    }
    return targets[0] || "pdf";
  }

  function refreshConvertForm() {
    if (!convertOp || !convertTarget) {
      return;
    }
    var op = convertOp.value;
    if (op === "convert") {
      convertTarget.disabled = false;
      var targets = convertTargetsForFiles(state.convert.modalFiles);
      if (!targets.length) {
        targets = ["png", "jpg", "pdf", "docx"];
      }
      var previous = convertTarget.value;
      convertTarget.textContent = "";
      targets.forEach(function (ext) {
        var opt = document.createElement("option");
        opt.value = ext;
        var cat = convertCategoryLabelForExt(ext);
        opt.textContent = ext.toUpperCase() + (cat ? ("（" + cat + "）") : "");
        convertTarget.appendChild(opt);
      });
      if (previous && targets.indexOf(previous) >= 0) {
        convertTarget.value = previous;
      } else {
        convertTarget.value = defaultTargetFor(targets, state.convert.modalFiles);
      }
    } else {
      convertTarget.disabled = true;
      var fixed = op === "pdf_to_docx" ? "docx" : "pdf";
      convertTarget.textContent = "";
      var one = document.createElement("option");
      one.value = fixed;
      one.textContent = fixed.toUpperCase() + (fixed === "pdf" ? "（保持 PDF）" : "");
      convertTarget.appendChild(one);
      convertTarget.value = fixed;
    }
    if (convertWatermarkField) {
      convertWatermarkField.hidden = op !== "watermark";
    }
    if (convertPasswordField) {
      convertPasswordField.hidden = !(op === "encrypt" || op === "decrypt");
    }
    var hints = {
      convert: "选好后点「开始转换」，转换在后台进行，可以继续做别的事。",
      compress: "压缩 PDF 会重新压缩图片并清理冗余数据，完成后会显示压缩前后大小。",
      split: "拆分页码范围写多段，用分号隔开，例如 1-2;3。",
      delete_pages: "填写要删除的页码，例如 2 或 1,3。",
      rotate: "页码范围留空表示旋转全部页面；选择旋转角度。",
      pdf_to_docx: "PDF 转 Word：装了 pdf2docx 会生成真 docx，没装会先给文本版并提示。",
      merge: "把多个 PDF 按顺序合并成一个。",
      images_to_pdf: "把多张图片按顺序合成一个 PDF，每张图一页。",
      watermark: "给 PDF 每页加斜向水印文字；中文会自动找系统字体。",
      encrypt: "给 PDF 设置打开密码。",
      decrypt: "去掉 PDF 的密码保护，需要填写正确密码。"
    };
    if (convertHint && !convertHint.classList.contains("is-error")) {
      convertHint.textContent = hints[op] || hints.convert;
    }
  }

  function renderConvertModalFiles() {
    if (!convertFiles) {
      return;
    }
    convertFiles.textContent = "";
    var files = state.convert.modalFiles || [];
    if (!files.length) {
      convertFiles.appendChild(makeEl("div", "convert-file-item", "还没有选择文件"));
      return;
    }
    files.forEach(function (p) {
      var item = makeEl("div", "convert-file-item", basenameOf(p) + " · " + p);
      item.title = p;
      convertFiles.appendChild(item);
    });
  }

  function defaultOpForFiles(paths) {
    var exts = [];
    (paths || []).forEach(function (p) {
      var ext = extOfName(basenameOf(p));
      if (ext && exts.indexOf(ext) < 0) {
        exts.push(ext);
      }
    });
    var imageExts = ["png", "jpg", "jpeg", "webp", "bmp", "tiff", "gif", "heic", "heif"];
    var allPdf = exts.length > 0 && exts.every(function (e) { return e === "pdf"; });
    var allImage = exts.length > 0 && exts.every(function (e) { return imageExts.indexOf(e) >= 0; });
    if (allPdf && (paths || []).length > 1) {
      return "merge";
    }
    if (allImage) {
      return "images_to_pdf";
    }
    return "convert";
  }

  function openConvertModal(paths, options) {
    var list = (paths || []).filter(function (p) { return typeof p === "string" && p.trim(); });
    if (!list.length) {
      toast("请先选择要转换的文件");
      return;
    }
    loadConvertFormats(false).then(function () {
      stopConvertPolling();
      state.convert.modalFiles = list;
      renderConvertModalFiles();
      convertOutDir.value = (options && options.defaultOutDir) ? options.defaultOutDir : dirnameOf(list[0]);
      convertPages.value = "";
      convertAngle.value = "90";
      convertQuality.value = "中";
      convertDpi.value = "150";
      convertWatermarkText.value = "";
      convertPassword.value = "";
      convertOp.value = (options && options.defaultOp) ? options.defaultOp : defaultOpForFiles(list);
      convertResults.textContent = "";
      convertProgress.hidden = true;
      if (convertStartBtn) {
        convertStartBtn.disabled = false;
      }
      if (convertHint) {
        convertHint.classList.remove("is-error");
      }
      refreshConvertForm();
      updateConvertProgress("排队", 0);
      convertModal.hidden = false;
    }).catch(function (err) {
      toast("加载转换格式失败：" + (err && err.message ? err.message : "网络错误"));
    });
  }

  function closeConvertModal() {
    if (convertModal) {
      convertModal.hidden = true;
    }
    stopConvertPolling();
  }

  function setConvertHint(text, isError) {
    if (!convertHint) {
      return;
    }
    convertHint.textContent = text || "";
    convertHint.classList.toggle("is-error", !!isError);
  }

  function convertStatusLabel(value) {
    var text = String(value || "").trim().toLowerCase();
    if (text === "queued") { return "排队"; }
    if (text === "running") { return "处理中"; }
    if (text === "done") { return "完成"; }
    if (text === "failed") { return "失败"; }
    return String(value || "排队");
  }

  function updateConvertProgress(label, progress) {
    var p = Math.max(0, Math.min(100, Number(progress) || 0));
    if (convertProgressText) {
      convertProgressText.textContent = label || "排队";
    }
    if (convertProgressPct) {
      convertProgressPct.textContent = Math.round(p) + "%";
    }
    if (convertProgressBar) {
      convertProgressBar.style.width = p + "%";
    }
  }

  function stopConvertPolling() {
    if (state.convert.pollTimer) {
      window.clearTimeout(state.convert.pollTimer);
      state.convert.pollTimer = null;
    }
    state.convert.pollJobId = "";
  }

  function openLocalPath(path, mode) {
    if (!path) {
      return;
    }
    apiJson("/api/files/open", "POST", {
      path: path,
      mode: mode || "file",
      session_id: state.activeId || ""
    }).then(function (data) {
      toast((data && data.message) || "已打开");
    }, function (err) {
      toast("打开失败：" + (err && err.message ? err.message : "网络错误"));
    });
  }

  function makeConvertResultRow(item) {
    var ok = !!item.ok;
    var row = makeEl("div", "convert-result-row" + (ok ? "" : " is-error"));
    var text = "";
    if (ok) {
      var outPath = item.out_path || (item.out_paths && item.out_paths[0]) || "";
      text = "✅ 已生成 " + (basenameOf(outPath) || "文件");
      if (item.size_after) {
        text += "（" + formatSize(item.size_after) + "）";
      }
      if (item.message) {
        text += " · " + item.message;
      }
    } else {
      var srcName = basenameOf(item.src || "");
      text = "❌ " + (srcName ? (srcName + "：") : "") + (item.error || "转换失败");
    }
    row.appendChild(makeEl("span", "convert-result-text", text));
    if (ok && item.out_path) {
      var folderBtn = makeEl("button", "task-btn", "打开所在文件夹");
      folderBtn.type = "button";
      folderBtn.addEventListener("click", function () {
        openLocalPath(dirnameOf(item.out_path), "folder");
      });
      row.appendChild(folderBtn);
      var fileBtn = makeEl("button", "task-btn", "打开文件");
      fileBtn.type = "button";
      fileBtn.addEventListener("click", function () {
        openLocalPath(item.out_path, "file");
      });
      row.appendChild(fileBtn);
    }
    return row;
  }

  function renderConvertResults(results, topError) {
    if (!convertResults) {
      return;
    }
    convertResults.textContent = "";
    var list = Array.isArray(results) ? results : [];
    if (!list.length && topError) {
      var row = makeEl("div", "convert-result-row is-error");
      row.appendChild(makeEl("span", "convert-result-text", "❌ " + topError));
      convertResults.appendChild(row);
      return;
    }
    list.forEach(function (item) {
      convertResults.appendChild(makeConvertResultRow(item));
    });
  }

  function pollConvertJob() {
    var jid = state.convert.pollJobId;
    if (!jid) {
      return;
    }
    api("/api/convert/jobs/" + encodeURIComponent(jid)).then(function (data) {
      if (state.convert.pollJobId !== jid) {
        return;
      }
      var label = data["状态"] || data.status_label || convertStatusLabel(data.status);
      var progress = (typeof data["进度"] === "number") ? data["进度"] : Number(data.progress || 0);
      updateConvertProgress(label, progress);
      if (label === "完成" || label === "失败") {
        if (convertStartBtn) {
          convertStartBtn.disabled = false;
        }
        var results = data["结果列表"] || data.results || [];
        renderConvertResults(results, data.error);
        if (label === "失败") {
          setConvertHint("转换失败：" + (data.error || "请查看下面的原因"), true);
        } else {
          setConvertHint("转换完成，共 " + results.length + " 项。", false);
        }
        loadConvertJobs();
        state.convert.pollTimer = null;
        state.convert.pollJobId = "";
        return;
      }
      state.convert.pollTimer = window.setTimeout(pollConvertJob, 400);
    }).catch(function () {
      if (state.convert.pollJobId !== jid) {
        return;
      }
      state.convert.pollTimer = window.setTimeout(pollConvertJob, 1200);
    });
  }

  function submitConvertFromModal() {
    var files = (state.convert.modalFiles || []).slice();
    if (!files.length) {
      setConvertHint("请先选择要转换的文件", true);
      return;
    }
    var op = convertOp.value;
    var to = convertTarget.value;
    var pages = convertPages.value.trim();
    var outDir = convertOutDir.value.trim();
    var payload = {
      files: files,
      op: op,
      to: to,
      preset: {
        quality: convertQuality.value,
        dpi: Number(convertDpi.value)
      },
      out_dir: outDir,
      session_id: state.activeId || ""
    };
    if (pages) {
      payload.pages = pages;
      payload.preset.pages = pages;
    }
    if (op === "rotate") {
      payload.angle = Number(convertAngle.value);
    }
    if (op === "watermark") {
      payload.text = convertWatermarkText.value;
    }
    if (op === "encrypt" || op === "decrypt") {
      payload.password = convertPassword.value;
    }
    stopConvertPolling();
    if (convertStartBtn) {
      convertStartBtn.disabled = true;
    }
    if (convertProgress) {
      convertProgress.hidden = false;
    }
    if (convertResults) {
      convertResults.textContent = "";
    }
    updateConvertProgress("排队", 0);
    setConvertHint("任务已提交，正在排队…", false);
    apiJson("/api/convert", "POST", payload).then(function (data) {
      if (!data || !data.job_id) {
        throw new Error("服务端没有返回任务编号");
      }
      state.convert.pollJobId = data.job_id;
      updateConvertProgress("排队", 0);
      if (convertHint) {
        convertHint.textContent = "任务已排队，正在等待处理…";
      }
      pollConvertJob();
    }).catch(function (err) {
      if (convertStartBtn) {
        convertStartBtn.disabled = false;
      }
      if (convertProgress) {
        convertProgress.hidden = true;
      }
      setConvertHint("提交失败：" + (err && err.message ? err.message : "网络错误"), true);
    });
  }

  function collectDropPaths(dataTransfer) {
    var paths = [];
    if (!dataTransfer) {
      return paths;
    }
    var texts = [];
    try {
      var uri = dataTransfer.getData("text/uri-list");
      if (uri) {
        texts = texts.concat(String(uri).split(/\r?\n/));
      }
    } catch (err) {}
    try {
      var plain = dataTransfer.getData("text/plain");
      if (plain) {
        texts.push(String(plain));
      }
    } catch (err2) {}
    texts.forEach(function (line) {
      var text = String(line || "").trim();
      if (!text || text.charAt(0) === "#") {
        return;
      }
      if (/^file:\/\//i.test(text)) {
        var p = text.replace(/^file:\/\//i, "");
        try {
          p = decodeURIComponent(p);
        } catch (err3) {}
        if (/^\/[A-Za-z]:/.test(p)) {
          p = p.slice(1);
        }
        if (p && paths.indexOf(p) < 0) {
          paths.push(p);
        }
      } else if (/^(\/|[A-Za-z]:[\\/]|\\\\)/.test(text)) {
        if (paths.indexOf(text) < 0) {
          paths.push(text);
        }
      }
    });
    if (dataTransfer.files && dataTransfer.files.length) {
      for (var i = 0; i < dataTransfer.files.length; i += 1) {
        var f = dataTransfer.files[i];
        if (f && f.path && paths.indexOf(f.path) < 0) {
          paths.push(f.path);
        }
      }
    }
    return paths;
  }

  function uploadDroppedForConvert(fileList) {
    var files = Array.prototype.slice.call(fileList || []);
    if (!files.length) {
      return;
    }
    if (files.length > 50) {
      toast("一次最多转换 50 个文件");
      return;
    }
    var paths = [];
    var allHavePaths = true;
    for (var i = 0; i < files.length; i += 1) {
      if (!files[i] || !files[i].path) {
        allHavePaths = false;
        break;
      }
      paths.push(files[i].path);
    }
    if (allHavePaths) {
      openConvertModal(paths);
      return;
    }
    var fd = new FormData();
    files.forEach(function (f) {
      fd.append("files", f, f.name || "文件");
    });
    toast("正在把文件交给本地服务…");
    api("/api/convert/upload", { method: "POST", body: fd }).then(function (data) {
      openConvertModal(data.files || [], { defaultOutDir: data.default_out_dir || "" });
    }).catch(function (err) {
      toast("上传失败：" + (err && err.message ? err.message : "网络错误"));
    });
  }

  function openConvertForDrop(dataTransfer) {
    var files = (dataTransfer && dataTransfer.files) ? Array.prototype.slice.call(dataTransfer.files) : [];
    var paths = collectDropPaths(dataTransfer);
    if (files.length) {
      var allHavePaths = files.every(function (f) { return !!(f && f.path); });
      if (allHavePaths) {
        openConvertModal(files.map(function (f) { return f.path; }));
        return;
      }
      if (paths.length >= files.length) {
        openConvertModal(paths);
        return;
      }
      uploadDroppedForConvert(files);
      return;
    }
    if (paths.length) {
      openConvertModal(paths);
      return;
    }
    toast("没有识别到可转换的文件");
  }

  function hideFileCtxMenu() {
    if (fileCtxMenu) {
      fileCtxMenu.hidden = true;
    }
    state.convert.ctxPath = "";
    state.convert.ctxName = "";
  }

  function convertJobStatusClass(job) {
    var status = String(job.status || "").toLowerCase();
    if (!status) {
      var label = job["状态"] || job.status_label || "";
      if (label === "排队") { status = "queued"; }
      else if (label === "处理中") { status = "running"; }
      else if (label === "完成") { status = "done"; }
      else if (label === "失败") { status = "failed"; }
    }
    return "is-" + (status || "queued");
  }

  function loadConvertJobs() {
    if (!convertJobsList) {
      return Promise.resolve();
    }
    return api("/api/convert/jobs").then(function (data) {
      state.convert.jobs = Array.isArray(data.jobs) ? data.jobs : [];
      renderConvertJobs();
      return data;
    }, function (err) {
      convertJobsList.textContent = "";
      convertJobsList.appendChild(makeEl("div", "convert-empty",
        "读取转换记录失败：" + (err && err.message ? err.message : "网络错误")));
    });
  }

  function retryConvertJob(job) {
    if (!job || !job.request) {
      toast("这条记录缺少原始参数，没法重试");
      return;
    }
    var payload = {};
    Object.keys(job.request).forEach(function (key) {
      if (key !== "job_id") {
        payload[key] = job.request[key];
      }
    });
    payload.session_id = state.activeId || payload.session_id || "";
    apiJson("/api/convert", "POST", payload).then(function (data) {
      toast("已重新提交转换任务");
      loadConvertJobs();
      return data;
    }).catch(function (err) {
      toast("重试失败：" + (err && err.message ? err.message : "网络错误"));
    });
  }

  function renderConvertJobs() {
    if (!convertJobsList) {
      return;
    }
    convertJobsList.textContent = "";
    var jobs = state.convert.jobs || [];
    if (!jobs.length) {
      convertJobsList.appendChild(makeEl("div", "convert-empty", "还没有转换记录"));
      return;
    }
    jobs.forEach(function (job) {
      var card = makeEl("div", "convert-job");
      var top = makeEl("div", "convert-job-top");
      var label = job["状态"] || job.status_label || convertStatusLabel(job.status);
      top.appendChild(makeEl("span", "convert-pill " + convertJobStatusClass(job), label));
      var files = Array.isArray(job.files) ? job.files : [];
      var names = files.map(function (p) { return basenameOf(p); }).join("、");
      var title = (job.op_label || job.op || "转换") + (names ? (" · " + names) : "");
      top.appendChild(makeEl("span", "convert-job-title", title));
      card.appendChild(top);

      var progress = (typeof job["进度"] === "number") ? job["进度"] : Number(job.progress || 0);
      var elapsed = (typeof job["用时"] === "number") ? job["用时"] : Number(job.elapsed || 0);
      var metaText = "进度 " + Math.round(progress) + "% · 用时 " + elapsed.toFixed(2) + " 秒";
      if (job.to) {
        metaText += " · 目标 " + String(job.to).toUpperCase();
      }
      card.appendChild(makeEl("div", "convert-job-meta", metaText));
      if (job.error) {
        card.appendChild(makeEl("div", "convert-job-meta", "失败原因：" + job.error));
      }
      var results = job["结果列表"] || job.results || [];
      results.forEach(function (item) {
        card.appendChild(makeConvertResultRow(item));
      });
      var actions = makeEl("div", "convert-job-actions");
      var retryBtn = makeEl("button", "task-btn", "重试");
      retryBtn.type = "button";
      retryBtn.addEventListener("click", function () {
        retryConvertJob(job);
      });
      actions.appendChild(retryBtn);
      card.appendChild(actions);
      convertJobsList.appendChild(card);
    });
  }

  function convertBindEvents() {
    if (convertOpenBtn) {
      convertOpenBtn.addEventListener("click", function () {
        setView(state.view === "convert" ? "chat" : "convert");
      });
    }
    if (convertBackBtn) {
      convertBackBtn.addEventListener("click", function () { setView("chat"); });
    }
    if (convertRefreshEnginesBtn) {
      convertRefreshEnginesBtn.addEventListener("click", function () {
        loadEngines(true);
      });
    }
    if (convertJobsRefreshBtn) {
      convertJobsRefreshBtn.addEventListener("click", function () {
        loadConvertJobs();
      });
    }
    if (convertPickFilesBtn && convertFileInput) {
      convertPickFilesBtn.addEventListener("click", function () {
        convertFileInput.click();
      });
      convertFileInput.addEventListener("change", function () {
        var picked = Array.prototype.slice.call(convertFileInput.files || []);
        convertFileInput.value = "";
        uploadDroppedForConvert(picked);
      });
    }
    if (convertModalCloseBtn) {
      convertModalCloseBtn.addEventListener("click", closeConvertModal);
    }
    if (convertCancelBtn) {
      convertCancelBtn.addEventListener("click", closeConvertModal);
    }
    if (convertModal) {
      convertModal.addEventListener("click", function (event) {
        if (event.target === convertModal) {
          closeConvertModal();
        }
      });
    }
    if (convertStartBtn) {
      convertStartBtn.addEventListener("click", submitConvertFromModal);
    }
    if (convertOp) {
      convertOp.addEventListener("change", refreshConvertForm);
    }
    if (fileCtxConvertBtn) {
      fileCtxConvertBtn.addEventListener("click", function (event) {
        event.stopPropagation();
        var targetPath = state.convert.ctxPath;
        hideFileCtxMenu();
        if (targetPath) {
          openConvertModal([targetPath], { defaultOutDir: dirnameOf(targetPath) });
        }
      });
    }
    if (fileTree) {
      fileTree.addEventListener("contextmenu", function (event) {
        var row = event.target && event.target.closest ? event.target.closest(".file-node") : null;
        if (!row) {
          hideFileCtxMenu();
          return;
        }
        var entryPath = row.dataset.path || "";
        var entryType = row.dataset.type || "file";
        if (!entryPath || entryType !== "file") {
          hideFileCtxMenu();
          return;
        }
        event.preventDefault();
        state.convert.ctxPath = entryPath;
        state.convert.ctxName = row.dataset.name || basenameOf(entryPath);
        if (fileCtxMenu) {
          fileCtxMenu.hidden = false;
          var x = Math.max(4, Math.min(event.clientX || 0, window.innerWidth - 210));
          var y = Math.max(4, Math.min(event.clientY || 0, window.innerHeight - 64));
          fileCtxMenu.style.left = x + "px";
          fileCtxMenu.style.top = y + "px";
        }
      });
    }
    document.addEventListener("click", function () {
      hideFileCtxMenu();
    });
    document.addEventListener("keydown", function (event) {
      if (event.key === "Escape") {
        hideFileCtxMenu();
        if (convertModal && !convertModal.hidden) {
          closeConvertModal();
        }
      }
    });
    window.addEventListener("resize", hideFileCtxMenu);

    // T28 整个工作台拖拽文件：拖到聊天区当附件，拖到其他地方弹转换面板
    if (workspace) {
      workspace.addEventListener("dragenter", function (event) {
        if (!hasFiles(event)) {
          return;
        }
        if (panelChat && panelChat.contains(event.target)) {
          return;
        }
        event.preventDefault();
        workspace.classList.add("is-dragover");
      });
      workspace.addEventListener("dragover", function (event) {
        if (!hasFiles(event)) {
          return;
        }
        if (panelChat && panelChat.contains(event.target)) {
          return;
        }
        event.preventDefault();
        if (event.dataTransfer) {
          event.dataTransfer.dropEffect = "copy";
        }
        workspace.classList.add("is-dragover");
      });
      workspace.addEventListener("dragleave", function (event) {
        if (!event.relatedTarget || !workspace.contains(event.relatedTarget)) {
          workspace.classList.remove("is-dragover");
        }
      });
      workspace.addEventListener("drop", function (event) {
        if (!hasFiles(event)) {
          return;
        }
        workspace.classList.remove("is-dragover");
        if (panelChat && panelChat.contains(event.target)) {
          // 聊天区拖拽走原来的附件上传
          return;
        }
        event.preventDefault();
        event.stopPropagation();
        openConvertForDrop(event.dataTransfer);
      });
    }
  }

  // ---------- T23「看懂它」：目标输入 → 授权门禁 → 纯静态报告 ----------

  function understandKindLabel(kind) {
    if (kind === "evidence") { return "【证据】"; }
    if (kind === "inferred") { return "【推断】"; }
    return "【未知】";
  }

  function understandKindClass(kind) {
    if (kind === "evidence") { return "is-evidence"; }
    if (kind === "inferred") { return "is-inferred"; }
    return "is-unknown";
  }

  function understandSourceLabel(source) {
    if (!source) {
      return "出处：无（没找到直接出处）";
    }
    if (source.url) {
      return "出处：" + source.url + ":" + (source.line || "?");
    }
    if (typeof source.offset === "number") {
      var hex = source.offset.toString(16).toUpperCase();
      var enc = source.encoding ? "，" + source.encoding : "";
      return "出处：" + (source.file || "?") + "（第 " + source.offset + " 字节 / 偏移 0x" + hex + enc + "）";
    }
    return "出处：" + (source.file || "?") + ":" + (source.line || "?");
  }

  function makeUnderstandSource(source) {
    var wrap = makeEl("div", "understand-source-wrap");
    if (!source) {
      wrap.appendChild(makeEl("div", "understand-source-empty", understandSourceLabel(source)));
      return wrap;
    }
    var btn = makeEl("button", "understand-source", understandSourceLabel(source) + "（点击展开原文）");
    btn.type = "button";
    btn.setAttribute("aria-expanded", "false");
    var pre = makeEl("pre", "understand-snippet", source.snippet || "（没有保存这一行原文）");
    pre.hidden = true;
    btn.addEventListener("click", function () {
      pre.hidden = !pre.hidden;
      btn.setAttribute("aria-expanded", pre.hidden ? "false" : "true");
      btn.textContent = understandSourceLabel(source) + (pre.hidden ? "（点击展开原文）" : "（点击收起原文）");
    });
    wrap.appendChild(btn);
    wrap.appendChild(pre);
    return wrap;
  }

  function makeUnderstandItem(item) {
    var kind = item && item.kind ? item.kind : "unknown";
    var card = makeEl("div", "understand-item " + understandKindClass(kind));
    var head = makeEl("div", "understand-item-head");
    head.appendChild(makeEl("span", "understand-tag " + understandKindClass(kind), understandKindLabel(kind)));
    head.appendChild(makeEl("span", "understand-item-title", item && item.title ? item.title : "（没有标题）"));
    card.appendChild(head);
    if (item && item.detail) {
      card.appendChild(makeEl("div", "understand-item-detail", item.detail));
    }
    card.appendChild(makeUnderstandSource(item ? item.source : null));
    if (item && Array.isArray(item.chain) && item.chain.length) {
      var chainBox = makeEl("div", "understand-chain");
      chainBox.appendChild(makeEl("span", "understand-chain-label", "调用链："));
      for (var i = 0; i < item.chain.length; i += 1) {
        if (i > 0) {
          chainBox.appendChild(makeEl("span", "understand-chain-arrow", " → "));
        }
        chainBox.appendChild(makeEl("span", "understand-chain-step", (i + 1) + ". " + item.chain[i]));
      }
      card.appendChild(chainBox);
    }
    return card;
  }

  function understandSetTab(tab) {
    var valid = ["overview", "evidence", "unknown"];
    if (valid.indexOf(tab) === -1) { tab = "overview"; }
    state.understand.activeTab = tab;
    if (understandResults) {
      var btns = understandResults.querySelectorAll(".understand-tab");
      for (var i = 0; i < btns.length; i += 1) {
        var active = btns[i].dataset.understandTab === tab;
        btns[i].classList.toggle("is-active", active);
        btns[i].setAttribute("aria-selected", active ? "true" : "false");
      }
    }
    if (understandTabOverview) { understandTabOverview.hidden = tab !== "overview"; }
    if (understandTabEvidence) { understandTabEvidence.hidden = tab !== "evidence"; }
    if (understandTabUnknown) { understandTabUnknown.hidden = tab !== "unknown"; }
  }

  function renderUnderstandDetails(report) {
    if (!understandDetails) { return; }
    understandDetails.textContent = "";
    function addRow(label, value) {
      var row = makeEl("div", "understand-detail-row");
      row.appendChild(makeEl("span", "understand-detail-label", label));
      row.appendChild(makeEl("span", "understand-detail-value", value || "没找到"));
      understandDetails.appendChild(row);
    }
    addRow("目标", report.target || "");
    addRow("框架 / 类型", report.framework || "未知");
    addRow("扫描文件数", String(report.files_scanned || 0));
    var pages = Array.isArray(report.pages) ? report.pages : [];
    addRow("页面", pages.map(function (p) {
      return (p.file || "") + (p.title ? "（" + p.title + "）" : "");
    }).join("、"));
    var channels = Array.isArray(report.ipc_channels) ? report.ipc_channels : [];
    addRow("IPC 通道", channels.map(function (c) {
      var parts = [c.channel || ""];
      if (c.sender) { parts.push("发:" + c.sender.file + ":" + c.sender.line); }
      if (c.receiver) { parts.push("收:" + c.receiver.file + ":" + c.receiver.line); }
      return parts.join(" ");
    }).join("；"));
    var paths = Array.isArray(report.local_paths) ? report.local_paths : [];
    addRow("读写本地路径", paths.map(function (p) {
      var op = p.op === "read" ? "读" : (p.op === "append" ? "追加写" : (p.op === "write" || !p.op ? "写" : p.op));
      var where = typeof p.offset === "number"
        ? (p.file || "?") + " 第 " + p.offset + " 字节"
        : (p.file || "?") + ":" + (p.line || "?");
      return op + " " + p.path + "（" + where + "）";
    }).join("；"));
    var urls = Array.isArray(report.network_urls) ? report.network_urls : [];
    addRow("联网地址", urls.map(function (u) { return u.url; }).join("、"));
    var deps = Array.isArray(report.dependencies) ? report.dependencies : [];
    addRow("依赖", deps.join("、"));
  }

  function renderUnderstandReport(report) {
    if (!report) { return; }
    var items = Array.isArray(report.items) ? report.items : [];
    var stats = report.stats || {};
    var evidenceCount = typeof stats.evidence === "number" ? stats.evidence : 0;
    var inferredCount = typeof stats.inferred === "number" ? stats.inferred : 0;
    var unknownCount = typeof stats.unknown === "number" ? stats.unknown : 0;
    if (understandStats) {
      understandStats.textContent = "证据 " + evidenceCount + " / 推断 " + inferredCount + " / 未知 " + unknownCount;
    }
    if (understandSummary) {
      understandSummary.textContent = report.summary || "分析完成。";
    }
    if (understandConclusions) {
      understandConclusions.textContent = "";
      var shown = 0;
      var conclusionItems = items.filter(function (it) {
        return it && it.kind !== "unknown";
      });
      conclusionItems.sort(function (a, b) {
        var ac = Array.isArray(a.chain) && a.chain.length ? 0 : 1;
        var bc = Array.isArray(b.chain) && b.chain.length ? 0 : 1;
        return ac - bc;
      });
      for (var i = 0; i < conclusionItems.length && shown < 12; i += 1) {
        var it = conclusionItems[i];
        var li = makeEl("li", "understand-conclusion");
        li.appendChild(makeEl("span", "understand-tag " + understandKindClass(it.kind), understandKindLabel(it.kind)));
        li.appendChild(document.createTextNode(" " + (it.title || "")));
        if (Array.isArray(it.chain) && it.chain.length) {
          li.appendChild(makeEl("div", "understand-chain-step", "调用链：" + it.chain.join(" → ")));
        }
        understandConclusions.appendChild(li);
        shown += 1;
      }
      if (!shown) {
        understandConclusions.appendChild(makeEl("li", "understand-empty", "没有找到可直接下结论的条目"));
      }
    }
    renderUnderstandDetails(report);
    if (understandTabEvidence) {
      understandTabEvidence.textContent = "";
      if (!items.length) {
        understandTabEvidence.appendChild(makeEl("div", "understand-empty", "报告里没有条目"));
      }
      items.forEach(function (item) {
        understandTabEvidence.appendChild(makeUnderstandItem(item));
      });
    }
    if (understandTabUnknown) {
      understandTabUnknown.textContent = "";
      var unknownItems = items.filter(function (item) { return item && item.kind === "unknown"; });
      if (!unknownItems.length) {
        understandTabUnknown.appendChild(makeEl("div", "understand-empty", "没有未知项"));
      }
      unknownItems.forEach(function (item) {
        understandTabUnknown.appendChild(makeUnderstandItem(item));
      });
    }
    understandSetTab(state.understand.activeTab || "overview");
  }

  function showUnderstandError(message) {
    if (!understandError) { return; }
    understandError.textContent = message || "分析失败";
    understandError.hidden = false;
  }

  function hideUnderstandError() {
    if (!understandError) { return; }
    understandError.textContent = "";
    understandError.hidden = true;
  }

  function runUnderstand() {
    if (state.understand.busy) { return; }
    hideUnderstandError();
    var target = understandTarget ? understandTarget.value.trim() : "";
    if (!target) {
      showUnderstandError("请填写要分析的本地文件夹 / 文件（支持 APK、exe、dll、ELF、Mach-O）或网址");
      return;
    }
    if (!understandAuth || !understandAuth.checked) {
      showUnderstandError("需要先勾选授权确认");
      return;
    }
    state.understand.busy = true;
    if (understandRunBtn) { understandRunBtn.disabled = true; }
    if (understandStatus) {
      understandStatus.hidden = false;
      understandStatus.textContent = "正在看…";
    }
    if (understandResults) { understandResults.hidden = true; }
    apiJson("/api/understand/run", "POST", { target: target, authorized: true })
      .then(function (data) {
        if (!data || !data.report) {
          throw new Error("分析结果格式不对");
        }
        state.understand.report = data.report;
        renderUnderstandReport(data.report);
        if (understandResults) { understandResults.hidden = false; }
        if (understandStatus) {
          understandStatus.hidden = true;
          understandStatus.textContent = "";
        }
      })
      .catch(function (err) {
        if (understandStatus) {
          understandStatus.hidden = true;
          understandStatus.textContent = "";
        }
        showUnderstandError(err && err.message ? err.message : "分析失败");
      })
      .then(function () {
        state.understand.busy = false;
        if (understandRunBtn) { understandRunBtn.disabled = false; }
      });
  }

  function understandBindEvents() {
    if (understandOpenBtn) {
      understandOpenBtn.addEventListener("click", function () {
        setView(state.view === "understand" ? "chat" : "understand");
      });
    }
    if (understandBackBtn) {
      understandBackBtn.addEventListener("click", function () { setView("chat"); });
    }
    if (understandRunBtn) {
      understandRunBtn.addEventListener("click", runUnderstand);
    }
    if (understandTarget) {
      understandTarget.addEventListener("keydown", function (event) {
        if (event.key === "Enter") {
          event.preventDefault();
          runUnderstand();
        }
      });
    }
    if (understandResults) {
      understandResults.addEventListener("click", function (event) {
        var btn = event.target && event.target.closest ? event.target.closest(".understand-tab") : null;
        if (!btn) { return; }
        understandSetTab(btn.dataset.understandTab || "overview");
      });
    }
  }

  // ---------- T51 插件库：安装确认、启用停用、卸载与插件源 ----------

  function pluginTypeLabel(type) {
    if (type === "mcp") { return "MCP 服务器"; }
    if (type === "prompt") { return "提示词包"; }
    if (type === "tool") { return "小工具"; }
    return "插件";
  }

  function pluginSetError(el, message) {
    if (!el) { return; }
    el.textContent = message || "";
    el.hidden = !message;
  }

  function loadPlugins() {
    return api("/api/plugins").then(function (data) {
      var list = data && Array.isArray(data.plugins)
        ? data.plugins
        : (data && Array.isArray(data.items) ? data.items : []);
      state.plugins.items = list;
      state.plugins.loaded = true;
      renderPlugins();
      return list;
    }, function (err) {
      state.plugins.loaded = true;
      if (pluginList) {
        pluginList.textContent = "";
        pluginList.appendChild(makeEl(
          "div",
          "plugins-empty",
          "读取插件列表失败：" + (err && err.message ? err.message : "网络错误")
        ));
      }
      return [];
    });
  }

  function renderPlugins() {
    if (!pluginList) {
      return;
    }
    var items = state.plugins.items || [];
    if (pluginCount) {
      pluginCount.textContent = String(items.length) + " 个";
    }
    pluginList.textContent = "";
    if (!items.length) {
      pluginList.appendChild(makeEl(
        "div",
        "plugins-empty",
        state.plugins.loaded
          ? "还没有安装插件。粘贴插件地址（或本地插件包路径）点安装，装什么由你自己定。"
          : "正在读取插件列表…"
      ));
      return;
    }
    items.forEach(function (item) {
      var enabled = item.enabled !== false;
      var card = makeEl("div", "plugin-card" + (enabled ? "" : " is-disabled"));
      var head = makeEl("div", "plugin-card-head");
      head.appendChild(makeEl("span", "plugin-name", String(item.name || item.id || "")));
      head.appendChild(makeEl("span", "plugin-badge", "v" + String(item.version || "")));
      head.appendChild(makeEl(
        "span",
        "plugin-badge plugin-type-badge",
        item.type_label || pluginTypeLabel(item.type)
      ));
      if (!enabled) {
        head.appendChild(makeEl("span", "plugin-badge is-off", "已停用"));
      }
      card.appendChild(head);

      if (item.description) {
        card.appendChild(makeEl("div", "plugin-desc", String(item.description)));
      }
      var perms = Array.isArray(item.permissions) ? item.permissions : [];
      var permRow = makeEl("div", "plugin-perm-row");
      permRow.appendChild(makeEl("span", "plugin-meta-label", "权限："));
      if (perms.length) {
        perms.forEach(function (perm) {
          permRow.appendChild(makeEl("span", "plugin-perm", String(perm)));
        });
      } else {
        permRow.appendChild(makeEl("span", "plugin-meta-value", "未声明"));
      }
      card.appendChild(permRow);

      var meta = makeEl("div", "plugin-meta");
      meta.appendChild(makeEl("span", "plugin-meta-label", "来源："));
      meta.appendChild(makeEl("span", "plugin-source", String(item.source || "（未知来源）")));
      card.appendChild(meta);

      if (item.type === "mcp") {
        var mcpRow = makeEl("div", "plugin-mcp-row");
        mcpRow.appendChild(makeEl(
          "span",
          "plugin-mcp-hint",
          "已自动加入 MCP 服务器，在智能体编辑里勾选即用。"
        ));
        var mcpBtn = makeEl("button", "task-btn", "去 MCP 服务器看看");
        mcpBtn.type = "button";
        mcpBtn.addEventListener("click", function () {
          setView("settings");
          var deadline = Date.now() + 2000;
          function scrollToMcp() {
            var target = document.getElementById("mcpPanel");
            if (target) {
              if (typeof target.scrollIntoView === "function") {
                target.scrollIntoView({ behavior: "smooth", block: "start" });
              }
              return;
            }
            if (Date.now() < deadline) {
              window.setTimeout(scrollToMcp, 80);
            }
          }
          window.setTimeout(scrollToMcp, 60);
        });
        mcpRow.appendChild(mcpBtn);
        card.appendChild(mcpRow);
      } else if (item.type === "prompt" && Array.isArray(item.prompts)) {
        var names = item.prompts.map(function (p) { return String(p.name || ""); }).filter(Boolean);
        card.appendChild(makeEl(
          "div",
          "plugin-extra",
          "包含 " + item.prompts.length + " 条提示词" + (names.length ? "：" + names.join("、") : "")
        ));
      } else if (item.type === "tool" && item.entry) {
        card.appendChild(makeEl("div", "plugin-extra", "入口脚本：" + String(item.entry)));
      }

      var actions = makeEl("div", "plugin-card-actions");
      var toggleLabel = makeEl("label", "remote-check plugin-toggle");
      var toggle = document.createElement("input");
      toggle.type = "checkbox";
      toggle.checked = enabled;
      toggle.setAttribute("aria-label", "启用插件 " + (item.name || ""));
      toggle.addEventListener("change", function () {
        toggle.disabled = true;
        var path = "/api/plugins/" + encodeURIComponent(item.id) +
          (toggle.checked ? "/enable" : "/disable");
        apiJson(path, "POST", {}).then(function () {
          toast(toggle.checked ? "已启用插件：" + item.name : "已停用插件：" + item.name);
          loadPlugins();
          loadMcpServers();
        }, function (err) {
          toggle.disabled = false;
          toggle.checked = !toggle.checked;
          toast("切换插件状态失败：" + (err && err.message ? err.message : "网络错误"));
        });
      });
      toggleLabel.appendChild(toggle);
      toggleLabel.appendChild(makeEl("span", "", enabled ? "启用" : "停用"));
      actions.appendChild(toggleLabel);

      var delBtn = makeEl("button", "task-btn danger", "卸载");
      delBtn.type = "button";
      delBtn.addEventListener("click", function () {
        var extra = item.type === "mcp" ? "它自动添加的 MCP 服务器也会一并删掉。" : "";
        if (!window.confirm("确定卸载插件「" + (item.name || item.id) + "」吗？" + extra)) {
          return;
        }
        delBtn.disabled = true;
        api("/api/plugins/" + encodeURIComponent(item.id), { method: "DELETE" }).then(function () {
          toast("已卸载插件：" + (item.name || item.id));
          loadPlugins();
          loadMcpServers();
          loadPluginSources();
        }, function (err) {
          delBtn.disabled = false;
          toast("卸载失败：" + (err && err.message ? err.message : "网络错误"));
        });
      });
      actions.appendChild(delBtn);
      card.appendChild(actions);
      pluginList.appendChild(card);
    });
  }

  function appendPluginConfirmRow(label, value) {
    if (!pluginConfirmDetail) {
      return;
    }
    var row = makeEl("div", "plugin-confirm-row");
    row.appendChild(makeEl("span", "plugin-confirm-label", label));
    row.appendChild(makeEl("span", "plugin-confirm-value", value));
    pluginConfirmDetail.appendChild(row);
  }

  function openPluginConfirm(preview) {
    if (!pluginConfirmOverlay || !pluginConfirmDetail) {
      return;
    }
    state.plugins.pending = preview;
    pluginSetError(pluginConfirmError, "");
    pluginConfirmDetail.textContent = "";
    var perms = Array.isArray(preview.permissions) ? preview.permissions : [];
    appendPluginConfirmRow("名称", String(preview.name || preview.id || ""));
    appendPluginConfirmRow("插件 id", String(preview.id || ""));
    appendPluginConfirmRow("版本", String(preview.version || ""));
    appendPluginConfirmRow("类型", preview.type_label || pluginTypeLabel(preview.type));
    appendPluginConfirmRow("来源", String(preview.source || ""));
    appendPluginConfirmRow("权限", perms.length ? perms.join("、") : "未声明任何权限");
    appendPluginConfirmRow("说明", String(preview.description || "（没有说明）"));
    if (preview.installed) {
      appendPluginConfirmRow("提示", "这个插件已经安装过了，需要先卸载再安装。");
    }
    if (pluginConfirmInstallBtn) {
      pluginConfirmInstallBtn.disabled = false;
      pluginConfirmInstallBtn.textContent = "确认安装";
    }
    pluginConfirmOverlay.hidden = false;
  }

  function closePluginConfirm() {
    state.plugins.pending = null;
    if (pluginConfirmOverlay) {
      pluginConfirmOverlay.hidden = true;
    }
    pluginSetError(pluginConfirmError, "");
    if (pluginConfirmInstallBtn) {
      pluginConfirmInstallBtn.disabled = false;
      pluginConfirmInstallBtn.textContent = "确认安装";
    }
  }

  function beginPluginInstall(source) {
    var raw = String(source || "").trim();
    if (!raw) {
      pluginSetError(pluginInstallError, "请先填写插件地址、本地插件包路径或插件源里的插件 id");
      return;
    }
    pluginSetError(pluginInstallError, "");
    if (pluginInstallBtn) {
      pluginInstallBtn.disabled = true;
      pluginInstallBtn.textContent = "正在检查…";
    }
    apiJson("/api/plugins/inspect", "POST", { source: raw }).then(function (data) {
      if (pluginInstallBtn) {
        pluginInstallBtn.disabled = false;
        pluginInstallBtn.textContent = "安装";
      }
      var preview = data && data.plugin ? data.plugin : (data && data.item ? data.item : null);
      if (!preview) {
        pluginSetError(pluginInstallError, "没有读到插件清单");
        return;
      }
      preview.install_source = raw;
      openPluginConfirm(preview);
    }, function (err) {
      if (pluginInstallBtn) {
        pluginInstallBtn.disabled = false;
        pluginInstallBtn.textContent = "安装";
      }
      pluginSetError(
        pluginInstallError,
        "插件校验没通过：" + (err && err.message ? err.message : "网络错误")
      );
    });
  }

  function confirmPluginInstall() {
    var preview = state.plugins.pending;
    if (!preview) {
      return;
    }
    var source = preview.install_source || preview.source || preview.id || "";
    pluginSetError(pluginConfirmError, "");
    if (pluginConfirmInstallBtn) {
      pluginConfirmInstallBtn.disabled = true;
      pluginConfirmInstallBtn.textContent = "正在安装…";
    }
    apiJson("/api/plugins/install", "POST", { source: source }).then(function (data) {
      var item = data && data.plugin ? data.plugin : (data && data.item ? data.item : {});
      toast("已安装插件：" + (item.name || preview.name || ""));
      closePluginConfirm();
      loadPlugins();
      loadMcpServers();
      loadPluginSources();
    }, function (err) {
      if (pluginConfirmInstallBtn) {
        pluginConfirmInstallBtn.disabled = false;
        pluginConfirmInstallBtn.textContent = "确认安装";
      }
      pluginSetError(
        pluginConfirmError,
        "安装失败：" + (err && err.message ? err.message : "网络错误")
      );
    });
  }

  function loadPluginSources() {
    return api("/api/plugin-sources").then(function (data) {
      state.plugins.sources = data && Array.isArray(data.sources) ? data.sources : [];
      var flat = [];
      state.plugins.sources.forEach(function (src) {
        var list = Array.isArray(src.plugins) ? src.plugins : [];
        list.forEach(function (p) {
          var row = {};
          Object.keys(p || {}).forEach(function (key) {
            row[key] = p[key];
          });
          row.source_id = src.id;
          row.source_url = src.url;
          flat.push(row);
        });
      });
      state.plugins.catalog = flat;
      state.plugins.sourcesLoaded = true;
      renderPluginSources();
      renderPluginCatalog();
      return flat;
    }, function (err) {
      state.plugins.sourcesLoaded = true;
      if (pluginSourceList) {
        pluginSourceList.textContent = "";
        pluginSourceList.appendChild(makeEl(
          "div",
          "plugins-empty",
          "读取插件源失败：" + (err && err.message ? err.message : "网络错误")
        ));
      }
      return [];
    });
  }

  function renderPluginSources() {
    if (!pluginSourceList) {
      return;
    }
    var sources = state.plugins.sources || [];
    pluginSourceList.textContent = "";
    if (!sources.length) {
      pluginSourceList.appendChild(makeEl(
        "div",
        "plugins-empty",
        "还没有添加插件源。填一个 JSON 索引地址就能拉插件列表。"
      ));
      return;
    }
    sources.forEach(function (src) {
      var row = makeEl("div", "plugin-source-row");
      var info = makeEl("div", "plugin-source-info");
      info.appendChild(makeEl("div", "plugin-source-url", String(src.url || "")));
      var count = Array.isArray(src.plugins) ? src.plugins.length : 0;
      if (src.error) {
        info.appendChild(makeEl("div", "plugin-source-state is-fail", String(src.error)));
      } else {
        info.appendChild(makeEl("div", "plugin-source-state", "已拉取到 " + count + " 个插件"));
      }
      row.appendChild(info);
      var delBtn = makeEl("button", "task-btn danger", "删除");
      delBtn.type = "button";
      delBtn.addEventListener("click", function () {
        delBtn.disabled = true;
        api("/api/plugin-sources?id=" + encodeURIComponent(src.id), { method: "DELETE" }).then(function () {
          toast("已删除插件源");
          loadPluginSources();
        }, function (err) {
          delBtn.disabled = false;
          pluginSetError(
            pluginSourceError,
            "删除插件源失败：" + (err && err.message ? err.message : "网络错误")
          );
        });
      });
      row.appendChild(delBtn);
      pluginSourceList.appendChild(row);
    });
  }

  function renderPluginCatalog() {
    if (!pluginSourcePlugins) {
      return;
    }
    var query = pluginSourceSearch ? String(pluginSourceSearch.value || "").trim().toLowerCase() : "";
    var installedIds = {};
    (state.plugins.items || []).forEach(function (item) {
      installedIds[String(item.id || "")] = true;
    });
    var items = (state.plugins.catalog || []).filter(function (item) {
      if (!query) {
        return true;
      }
      var hay = [
        item.id, item.name, item.description, item.author, item.type, item.type_label
      ].join(" ").toLowerCase();
      return hay.indexOf(query) !== -1;
    });
    pluginSourcePlugins.textContent = "";
    if (!(state.plugins.sources || []).length) {
      pluginSourcePlugins.appendChild(makeEl(
        "div",
        "plugins-empty",
        "还没有添加插件源，先在上面填一个 JSON 索引地址。"
      ));
      return;
    }
    if (!items.length) {
      pluginSourcePlugins.appendChild(makeEl(
        "div",
        "plugins-empty",
        query ? "没有找到匹配的插件。" : "插件源里还没有可安装的插件。"
      ));
      return;
    }
    items.forEach(function (item) {
      var card = makeEl("div", "plugin-card plugin-catalog-card");
      var head = makeEl("div", "plugin-card-head");
      head.appendChild(makeEl("span", "plugin-name", String(item.name || item.id || "")));
      if (item.version) {
        head.appendChild(makeEl("span", "plugin-badge", "v" + String(item.version)));
      }
      head.appendChild(makeEl(
        "span",
        "plugin-badge plugin-type-badge",
        item.type_label || pluginTypeLabel(item.type)
      ));
      if (installedIds[String(item.id || "")]) {
        head.appendChild(makeEl("span", "plugin-badge", "已安装"));
      }
      card.appendChild(head);
      if (item.description) {
        card.appendChild(makeEl("div", "plugin-desc", String(item.description)));
      }
      var perms = Array.isArray(item.permissions) ? item.permissions : [];
      if (perms.length) {
        var permRow = makeEl("div", "plugin-perm-row");
        permRow.appendChild(makeEl("span", "plugin-meta-label", "权限："));
        perms.forEach(function (perm) {
          permRow.appendChild(makeEl("span", "plugin-perm", String(perm)));
        });
        card.appendChild(permRow);
      }
      var meta = makeEl("div", "plugin-meta");
      meta.appendChild(makeEl("span", "plugin-meta-label", "来自插件源："));
      meta.appendChild(makeEl("span", "plugin-source", String(item.source_url || "")));
      card.appendChild(meta);
      var actions = makeEl("div", "plugin-card-actions");
      var installBtn = makeEl("button", "task-btn primary", "安装");
      installBtn.type = "button";
      installBtn.addEventListener("click", function () {
        if (!item.url && !item.id) {
          pluginSetError(pluginInstallError, "这个插件条目没有可用的安装地址或 id");
          return;
        }
        beginPluginInstall(item.url || item.id);
      });
      actions.appendChild(installBtn);
      card.appendChild(actions);
      pluginSourcePlugins.appendChild(card);
    });
  }

  function addPluginSource() {
    var url = pluginSourceUrl ? String(pluginSourceUrl.value || "").trim() : "";
    if (!url) {
      pluginSetError(pluginSourceError, "请填写插件源地址（一个 JSON 索引 URL）");
      return;
    }
    pluginSetError(pluginSourceError, "");
    if (pluginSourceAddBtn) {
      pluginSourceAddBtn.disabled = true;
      pluginSourceAddBtn.textContent = "正在添加…";
    }
    apiJson("/api/plugin-sources", "POST", { url: url }).then(function () {
      if (pluginSourceAddBtn) {
        pluginSourceAddBtn.disabled = false;
        pluginSourceAddBtn.textContent = "添加插件源";
      }
      if (pluginSourceUrl) {
        pluginSourceUrl.value = "";
      }
      toast("已添加插件源，正在拉取列表…");
      loadPluginSources();
    }, function (err) {
      if (pluginSourceAddBtn) {
        pluginSourceAddBtn.disabled = false;
        pluginSourceAddBtn.textContent = "添加插件源";
      }
      pluginSetError(
        pluginSourceError,
        "添加插件源失败：" + (err && err.message ? err.message : "网络错误")
      );
    });
  }

  function pluginsBindEvents() {
    if (pluginsBackBtn) {
      pluginsBackBtn.addEventListener("click", function () { setView("chat"); });
    }
    if (pluginsRefreshBtn) {
      pluginsRefreshBtn.addEventListener("click", function () {
        loadPlugins();
        loadPluginSources();
      });
    }
    if (pluginInstallBtn) {
      pluginInstallBtn.addEventListener("click", function () {
        beginPluginInstall(pluginInstallSource ? pluginInstallSource.value : "");
      });
    }
    if (pluginInstallSource) {
      pluginInstallSource.addEventListener("keydown", function (event) {
        if (event.key === "Enter") {
          event.preventDefault();
          beginPluginInstall(pluginInstallSource.value);
        }
      });
    }
    if (pluginSourceAddBtn) {
      pluginSourceAddBtn.addEventListener("click", addPluginSource);
    }
    if (pluginSourceUrl) {
      pluginSourceUrl.addEventListener("keydown", function (event) {
        if (event.key === "Enter") {
          event.preventDefault();
          addPluginSource();
        }
      });
    }
    if (pluginSourcesRefreshBtn) {
      pluginSourcesRefreshBtn.addEventListener("click", function () {
        pluginSetError(pluginSourceError, "");
        loadPluginSources();
      });
    }
    if (pluginSourceSearch) {
      pluginSourceSearch.addEventListener("input", renderPluginCatalog);
    }
    if (pluginConfirmCloseBtn) {
      pluginConfirmCloseBtn.addEventListener("click", closePluginConfirm);
    }
    if (pluginConfirmCancelBtn) {
      pluginConfirmCancelBtn.addEventListener("click", closePluginConfirm);
    }
    if (pluginConfirmInstallBtn) {
      pluginConfirmInstallBtn.addEventListener("click", confirmPluginInstall);
    }
    if (pluginConfirmOverlay) {
      pluginConfirmOverlay.addEventListener("click", function (event) {
        if (event.target === pluginConfirmOverlay) {
          closePluginConfirm();
        }
      });
    }
    document.addEventListener("keydown", function (event) {
      if (event.key === "Escape" && pluginConfirmOverlay && !pluginConfirmOverlay.hidden) {
        closePluginConfirm();
      }
    });
  }

  function setView(view) {
    if (["sessions", "chat", "task", "files", "convert", "understand", "plugins", "browser", "git", "map", "automation", "phone", "computer", "settings", "mobile"].indexOf(view) === -1) {
      return;
    }
    state.view = view;
    workspace.dataset.view = view;
    if (state.split.enabled && workspace.classList.contains("is-split") && isSplitView(view) &&
        state.split.left !== view && state.split.right !== view) {
      state.split.left = view;
      applySplitLayout();
      saveSplitState();
    }
    var tabs = tabbar.querySelectorAll(".tab-btn");
    for (var i = 0; i < tabs.length; i += 1) {
      var active = tabs[i].dataset.view === view;
      tabs[i].classList.toggle("is-active", active);
      tabs[i].setAttribute("aria-pressed", active ? "true" : "false");
    }
    var onGit = view === "git";
    var onSettings = view === "settings";
    var onAutomation = view === "automation";
    var onFiles = view === "files";
    var onConvert = view === "convert";
    var onUnderstand = view === "understand";
    var onPlugins = view === "plugins";
    var onBrowser = view === "browser";
    var onPhone = view === "phone";
    var onComputer = view === "computer";
    if (filesOpenBtn) {
      filesOpenBtn.classList.toggle("is-active", onFiles);
      filesOpenBtn.setAttribute("aria-pressed", onFiles ? "true" : "false");
    }
    if (convertOpenBtn) {
      convertOpenBtn.classList.toggle("is-active", onConvert);
      convertOpenBtn.setAttribute("aria-pressed", onConvert ? "true" : "false");
    }
    if (understandOpenBtn) {
      understandOpenBtn.classList.toggle("is-active", onUnderstand);
      understandOpenBtn.setAttribute("aria-pressed", onUnderstand ? "true" : "false");
    }
    if (browserOpenBtn) {
      browserOpenBtn.classList.toggle("is-active", onBrowser);
      browserOpenBtn.setAttribute("aria-pressed", onBrowser ? "true" : "false");
    }
    if (automationOpenBtn) {
      automationOpenBtn.classList.toggle("is-active", onAutomation);
      automationOpenBtn.setAttribute("aria-pressed", onAutomation ? "true" : "false");
    }
    if (phoneOpenBtn) {
      phoneOpenBtn.classList.toggle("is-active", onPhone);
      phoneOpenBtn.setAttribute("aria-pressed", onPhone ? "true" : "false");
    }
    if (computerOpenBtn) {
      computerOpenBtn.classList.toggle("is-active", onComputer);
      computerOpenBtn.setAttribute("aria-pressed", onComputer ? "true" : "false");
    }
    gitOpenBtn.classList.toggle("is-active", onGit);
    gitOpenBtn.setAttribute("aria-pressed", onGit ? "true" : "false");
    var onMobile = view === "mobile";
    if (mobileOpenBtn) {
      mobileOpenBtn.classList.toggle("is-active", onMobile);
      mobileOpenBtn.setAttribute("aria-pressed", onMobile ? "true" : "false");
    }
    if (settingsOpenBtn) {
      settingsOpenBtn.classList.toggle("is-active", onSettings);
      settingsOpenBtn.setAttribute("aria-pressed", onSettings ? "true" : "false");
    }
    if (onGit) {
      if (!state.gitRemotes.length) {
        loadGitRemotes().catch(function (err) {
          toast("加载远程仓库失败：" + (err && err.message ? err.message : "网络错误"));
        });
      } else if (state.gitActiveRemoteId &&
          state.gitIssuesFor !== state.gitActiveRemoteId && !state.gitIssueLoading) {
        loadGitIssues();
      } else {
        renderGitRemotes();
        renderGitIssues();
      }
    }
    if (onSettings) {
      renderMobile();
      renderNotifications();
      renderRemoteHosts();
      renderCompressSetting();
      renderAutoSpeakSetting();
      state.lastMobilePollAt = Date.now();
      loadMobileStatus(true);
      loadNotifications();
      loadRemoteHosts();
      loadAgentSettings();
      loadMcpServers();
      loadCompressSetting();
      loadCompressStats();
      loadAbout();
      loadEngines(false);
    }
    if (view === "map") {
      window.setTimeout(mapResize, 0);
      mapResize();
      if (!state.map.listLoaded) {
        mapLoadList();
      } else if (!state.map.graph && state.map.maps.length) {
        mapLoadMap(state.map.maps[0].id).catch(function (err) {
          toast("加载地图失败：" + (err && err.message ? err.message : "网络错误"));
        });
      }
    }
    if (view === "chat") {
      messageInput.focus();
    }
    if (onAutomation) {
      loadAutomation();
    }
    if (onFiles) {
      filesOnShow();
    }
    if (onConvert) {
      loadEngines(false);
      loadConvertJobs();
      loadConvertFormats(false).catch(function () {});
    }
    if (onBrowser) {
      syncBrowserControls();
    }
    if (onPhone) {
      phoneOnShow();
    }
    if (onComputer) {
      computerOnShow();
    }
    if (onPlugins) {
      loadPlugins();
      loadPluginSources();
    }
  }

  function autoResize() {
    messageInput.style.height = "auto";
    messageInput.style.height = Math.min(messageInput.scrollHeight, 128) + "px";
  }

  // ---------- 事件绑定 ----------

  // ---------- T33 群聊事件：建群、筛选、@联想、工作过程展开 ----------

  if (newGroupBtn) {
    newGroupBtn.addEventListener("click", openGroupCreateDialog);
  }
  if (groupModeEntry) {
    groupModeEntry.addEventListener("click", openGroupMode);
  }
  if (sessionFilterClearBtn) {
    sessionFilterClearBtn.addEventListener("click", function () {
      state.agentFilter = "";
      renderSessions();
      renderAgents();
    });
  }
  if (groupCreateOverlay) {
    groupCreateOverlay.addEventListener("click", function (event) {
      if (event.target === groupCreateOverlay) {
        closeGroupCreateDialog();
      }
    });
  }
  if (groupCreateCloseBtn) {
    groupCreateCloseBtn.addEventListener("click", closeGroupCreateDialog);
  }
  if (groupCreateCancelBtn) {
    groupCreateCancelBtn.addEventListener("click", closeGroupCreateDialog);
  }
  if (groupCreateConfirmBtn) {
    groupCreateConfirmBtn.addEventListener("click", createGroupFromDialog);
  }
  if (mentionList) {
    mentionList.addEventListener("click", function (event) {
      var btn = event.target.closest(".mention-item");
      if (!btn) {
        return;
      }
      selectMention(Number(btn.dataset.index));
    });
  }
  if (mentionPopover) {
    mentionPopover.addEventListener("mousedown", function (event) {
      // 点候选时别让输入框失焦
      event.preventDefault();
    });
  }
  document.addEventListener("mousedown", function (event) {
    if (!state.groupMention.open) {
      return;
    }
    if (mentionPopover && mentionPopover.contains(event.target)) {
      return;
    }
    if (event.target === messageInput) {
      return;
    }
    closeMentionPopover();
  });
  document.addEventListener("keydown", function (event) {
    if (event.key !== "Escape") {
      return;
    }
    if (state.groupMention.open) {
      closeMentionPopover();
      return;
    }
    if (groupCreateOverlay && !groupCreateOverlay.hidden) {
      closeGroupCreateDialog();
    }
    if (sessionAgentOverlay && !sessionAgentOverlay.hidden) {
      closeSessionAgentDialog();
    }
  });
  if (messageFeed) {
    messageFeed.addEventListener("click", function (event) {
      // T47：每条智能体回复下面的「🔊 念 / ⏹ 停」按钮
      var speakBtn = event.target.closest(".msg-speak-btn");
      if (speakBtn) {
        var speakId = speakBtn.dataset.msgId || "";
        var speakMsg = null;
        for (var mi = 0; mi < state.messages.length; mi += 1) {
          if (speechMessageId(state.messages[mi]) === speakId) {
            speakMsg = state.messages[mi];
            break;
          }
        }
        if (speakMsg) {
          toggleSpeechMessage(speakMsg);
        }
        return;
      }
      var toggle = event.target.closest(".group-work-toggle");
      if (toggle) {
        toggleGroupWork(toggle.dataset.taskId);
        return;
      }
      var diffToggle = event.target.closest(".chat-diff-toggle");
      if (diffToggle) {
        var diffCard = diffToggle.closest(".chat-diff");
        if (!diffCard) {
          return;
        }
        var collapsed = !diffCard.classList.contains("is-collapsed");
        diffCard.classList.toggle("is-collapsed", collapsed);
        var diffWork = state.groupWork[diffToggle.dataset.diffTask || ""];
        if (diffWork) {
          diffWork.diffOpen = !collapsed;
        }
        return;
      }
      var diffHead = event.target.closest(".chat-diff-file-head");
      if (diffHead) {
        var fileCard = diffHead.closest(".chat-diff-file");
        if (!fileCard) {
          return;
        }
        var fileOpen = !fileCard.classList.contains("is-open");
        fileCard.classList.toggle("is-open", fileOpen);
        var arrow = diffHead.querySelector(".chat-diff-arrow");
        if (arrow) {
          arrow.textContent = fileOpen ? "▾" : "▸";
        }
        var fileWork = state.groupWork[diffHead.dataset.diffTask || ""];
        if (fileWork) {
          if (!fileWork.diffFilesOpen || typeof fileWork.diffFilesOpen !== "object") {
            fileWork.diffFilesOpen = {};
          }
          fileWork.diffFilesOpen[diffHead.dataset.diffFile || ""] = fileOpen;
        }
        return;
      }
      var head = event.target.closest(".step-head");
      if (!head) {
        return;
      }
      var li = head.closest(".step");
      if (!li || !li.dataset.workStepKey) {
        return;
      }
      var expanded = li.classList.toggle("is-expanded");
      state.groupStepExpanded[li.dataset.workStepKey] = expanded;
    });
  }
  if (statsToggle) {
    statsToggle.addEventListener("click", function () {
      state.stats.open = !state.stats.open;
      renderSessionStats();
    });
  }

  newSessionBtn.addEventListener("click", openSessionAgentDialog);
  if (agentNewSessionBtn) {
    agentNewSessionBtn.addEventListener("click", openSessionAgentDialog);
  }
  if (sessionAgentCancelBtn) {
    sessionAgentCancelBtn.addEventListener("click", closeSessionAgentDialog);
  }
  if (sessionAgentCloseBtn) {
    sessionAgentCloseBtn.addEventListener("click", closeSessionAgentDialog);
  }
  if (sessionAgentConfirmBtn) {
    sessionAgentConfirmBtn.addEventListener("click", confirmSessionAgentChoice);
  }
  if (sessionAgentOverlay) {
    sessionAgentOverlay.addEventListener("click", function (event) {
      if (event.target === sessionAgentOverlay) {
        closeSessionAgentDialog();
      }
    });
  }

  sessionList.addEventListener("click", function (event) {
    var actionEl = event.target.closest("[data-action]");
    var itemEl = event.target.closest(".conv-item");
    if (!actionEl || !itemEl) {
      return;
    }
    var session = findSession(itemEl.dataset.id);
    if (!session) {
      return;
    }
    var action = actionEl.dataset.action;

    if (action === "select") {
      if (state.activeId !== session.id) {
        selectSession(session.id);
      }
      if (state.view !== "chat") {
        setView("chat");
      }
      return;
    }

    if (action === "rename") {
      var nextTitle = window.prompt("输入新的会话名称：", session.title || "新会话");
      if (nextTitle === null) {
        return;
      }
      nextTitle = nextTitle.trim();
      if (!nextTitle) {
        toast("会话名不能为空");
        return;
      }
      apiJson("/api/sessions/" + encodeURIComponent(session.id), "PATCH", { title: nextTitle })
        .then(function (data) {
          if (data.session) {
            updateSessionLocal(data.session);
          } else {
            session.title = nextTitle;
          }
          renderSessions();
          renderChat();
          toast("已改名");
        })
        .catch(function (err) {
          toast("改名失败：" + err.message);
        });
      return;
    }

    if (action === "delete") {
      if (!window.confirm("确定删除会话「" + (session.title || "新会话") + "」吗？")) {
        return;
      }
      api("/api/sessions/" + encodeURIComponent(session.id), { method: "DELETE" })
        .then(function () {
          state.sessions = state.sessions.filter(function (s) {
            return s.id !== session.id;
          });
          if (state.activeId === session.id) {
            state.activeId = null;
            state.messages = [];
            state.task = null;
            state.steps = [];
            state.expandedSteps = {};
          }
          state.activeId = pickActiveId();
          saveActiveId(state.activeId);
          renderSessions();
          renderChat();
          renderTask();
          toast("已删除会话");
          if (state.activeId) {
            loadSessionTasks(state.activeId);
            return loadMessages(state.activeId);
          }
          return null;
        })
        .catch(function (err) {
          toast("删除失败：" + err.message);
        });
    }
  });

  stopTaskBtn.addEventListener("click", stopCurrentTask);
  retryTaskBtn.addEventListener("click", retryCurrentTask);

  sendNotesBtn.addEventListener("click", sendReviewNotes);
  showDraftBtn.addEventListener("click", function () {
    if (!state.task) {
      return;
    }
    state.reviewDraftOpen = !state.reviewDraftOpen;
    if (state.reviewDraftOpen && (!state.review || state.reviewTaskId !== state.task.id)) {
      loadReview(state.task.id);
    }
    renderReview();
  });
  copyDraftBtn.addEventListener("click", copyDraft);

  // ---------- T14a 手机与通知事件 ----------

  if (mobileOpenBtn) {
    mobileOpenBtn.addEventListener("click", function () {
      if (state.view === "mobile") {
        setView("chat");
      } else {
        setView("mobile");
      }
    });
  }
  if (mobileBackBtn) {
    mobileBackBtn.addEventListener("click", function () {
      setView("chat");
    });
  }
  if (settingsOpenBtn) {
    settingsOpenBtn.addEventListener("click", function () {
      if (state.view === "settings") {
        setView("chat");
      } else {
        setView("settings");
      }
    });
  }
  if (settingsBackBtn) {
    settingsBackBtn.addEventListener("click", function () {
      setView("chat");
    });
  }
  if (compressEnabled) {
    compressEnabled.addEventListener("change", function () {
      saveCompressSetting(compressEnabled.checked);
    });
  }
  if (autoSpeakEnabled) {
    autoSpeakEnabled.addEventListener("change", function () {
      saveAutoSpeakSetting(autoSpeakEnabled.checked);
    });
  }
  if (taskRawBtn) {
    taskRawBtn.addEventListener("click", function () {
      if (state.task && state.task.id) {
        openRawViewer(state.task.id);
      }
    });
  }
  if (taskCompressToggle) {
    taskCompressToggle.addEventListener("change", function () {
      toggleTaskCompress(state.task, taskCompressToggle.checked);
    });
  }
  if (rawCloseBtn) {
    rawCloseBtn.addEventListener("click", closeRawViewer);
  }
  if (rawModal) {
    rawModal.addEventListener("click", function (event) {
      if (event.target === rawModal) {
        closeRawViewer();
      }
    });
  }
  if (rawPrevBtn) {
    rawPrevBtn.addEventListener("click", function () {
      loadRawItemAt(state.raw.index - 1);
    });
  }
  if (rawNextBtn) {
    rawNextBtn.addEventListener("click", function () {
      loadRawItemAt(state.raw.index + 1);
    });
  }
  document.addEventListener("keydown", function (event) {
    if (event.key === "Escape" && rawModal && !rawModal.hidden) {
      closeRawViewer();
    }
  });
  if (mobileEnableBtn) {
    mobileEnableBtn.addEventListener("click", enableMobile);
  }
  if (mobileDisableBtn) {
    mobileDisableBtn.addEventListener("click", disableMobile);
  }
  if (mobileNewCodeBtn) {
    mobileNewCodeBtn.addEventListener("click", newPairingCode);
  }
  if (mobileDevices) {
    mobileDevices.addEventListener("click", function (event) {
      var btn = event.target.closest('[data-action="delete-device"]');
      if (!btn) {
        return;
      }
      var row = event.target.closest(".mobile-device");
      var nameEl = row ? row.querySelector(".mobile-device-name") : null;
      revokeDevice(btn.dataset.id, nameEl ? nameEl.textContent : "");
    });
  }
  if (notifyBuiltin) {
    notifyBuiltin.addEventListener("click", function (event) {
      var btn = event.target.closest("[data-action]");
      var row = event.target.closest(".notify-row");
      if (!btn || !row) {
        return;
      }
      var action = btn.dataset.action;
      if (action === "save" || action === "clear") {
        saveBuiltinNotify(row.dataset.kind, action, row);
      }
    });
  }
  if (notifyCustomForm) {
    notifyCustomForm.addEventListener("submit", addCustomNotify);
  }
  if (notifyCustomList) {
    notifyCustomList.addEventListener("click", function (event) {
      var btn = event.target.closest('[data-action="delete-custom"]');
      if (!btn) {
        return;
      }
      var row = event.target.closest(".notify-custom-item");
      var nameEl = row ? row.querySelector(".notify-custom-name") : null;
      deleteCustomNotify(btn.dataset.id, nameEl ? nameEl.textContent : "");
    });
  }
  if (notifyTestBtn) {
    notifyTestBtn.addEventListener("click", testNotification);
  }

  // ---------- T14b 远程主机事件 ----------

  if (remoteCloudAuth) {
    remoteCloudAuth.addEventListener("change", function () {
      syncRemoteAuthFields(remoteCloudAuth, remoteCloudKeyField, remoteCloudPassField);
    });
  }
  if (remoteHostAuth) {
    remoteHostAuth.addEventListener("change", function () {
      syncRemoteAuthFields(remoteHostAuth, remoteHostKeyField, remoteHostPassField);
    });
  }
  if (remoteProbeBtn) {
    remoteProbeBtn.addEventListener("click", probeCloudPort);
  }
  if (remoteCloudForm) {
    remoteCloudForm.addEventListener("submit", createCloudHost);
  }
  if (remoteAddBtn) {
    remoteAddBtn.addEventListener("click", function () {
      openRemoteHostForm(null, null);
    });
  }
  if (remoteCancelBtn) {
    remoteCancelBtn.addEventListener("click", function () {
      remoteHostForm.hidden = true;
    });
  }
  if (remoteHostForm) {
    remoteHostForm.addEventListener("submit", saveRemoteHost);
  }
  if (remoteHostList) {
    remoteHostList.addEventListener("click", function (event) {
      var btn = event.target.closest("[data-action]");
      var item = event.target.closest(".remote-host-item");
      if (!btn || !item) {
        return;
      }
      var id = item.dataset.id;
      var action = btn.dataset.action;
      var host = findRemoteHost(id);
      if (action === "test") {
        testRemoteHost(id);
      } else if (action === "edit") {
        if (host) {
          openRemoteHostForm(host);
        }
      } else if (action === "delete") {
        deleteRemoteHost(id, host ? host.name : "");
      } else if (action === "init") {
        openRemoteInit(id);
      }
    });
  }
  if (remoteInitPlanBtn) {
    remoteInitPlanBtn.addEventListener("click", loadRemoteInitPlan);
  }
  if (remoteInitRunBtn) {
    remoteInitRunBtn.addEventListener("click", runRemoteInit);
  }
  if (remoteRunBtn) {
    remoteRunBtn.addEventListener("click", runRemoteCommand);
  }
  if (remoteRunCmd) {
    remoteRunCmd.addEventListener("keydown", function (event) {
      if (event.key === "Enter" && !event.isComposing) {
        event.preventDefault();
        runRemoteCommand();
      }
    });
  }

  // ---------- T11 Git 事件 ----------

  gitOpenBtn.addEventListener("click", function () {
    if (state.view === "git") {
      setView("chat");
    } else {
      setView("git");
    }
  });
  gitBackBtn.addEventListener("click", function () {
    setView("chat");
  });
  gitAddRemoteBtn.addEventListener("click", function () {
    openGitRemoteForm(null);
  });
  gitCancelRemoteBtn.addEventListener("click", function () {
    gitRemoteForm.hidden = true;
  });
  gitRemoteForm.addEventListener("submit", saveGitRemote);
  gitPlatform.addEventListener("change", function () {
    if (!gitBaseUrl.value.trim() || gitBaseUrl.value.trim() === "https://api.github.com" ||
        gitBaseUrl.value.trim() === "https://gitee.com/api/v5" ||
        gitBaseUrl.value.trim() === "https://gitlab.com/api/v4") {
      gitBaseUrl.value = "";
      gitBaseUrl.placeholder = platformDefaultBase(gitPlatform.value);
    }
    if (!gitDefaultBranch.value.trim() || gitDefaultBranch.value.trim() === "main" ||
        gitDefaultBranch.value.trim() === "master") {
      gitDefaultBranch.value = "";
      gitDefaultBranch.placeholder = platformDefaultBranch(gitPlatform.value);
    }
  });
  gitRemoteList.addEventListener("click", function (event) {
    var actionEl = event.target.closest("[data-action]");
    var itemEl = event.target.closest(".git-remote-item");
    if (!actionEl || !itemEl) {
      return;
    }
    var id = itemEl.dataset.id;
    var action = actionEl.dataset.action;
    if (action === "select") {
      selectGitRemote(id);
    } else if (action === "test") {
      testGitRemote(id);
    } else if (action === "edit") {
      openGitRemoteForm(findGitRemote(id));
    } else if (action === "delete") {
      deleteGitRemote(id);
    }
  });
  gitIssueState.addEventListener("change", function () {
    if (state.gitActiveRemoteId) {
      loadGitIssues();
    }
  });
  gitIssueList.addEventListener("click", function (event) {
    var btn = event.target.closest("[data-action='to-task']");
    if (!btn) {
      return;
    }
    createTaskFromIssue(btn, btn.dataset.number);
  });
  gitBranchBtn.addEventListener("click", createGitBranchForTask);
  gitPrDraftBtn.addEventListener("click", openGitPrDraft);
  gitPrCancelBtn.addEventListener("click", function () {
    state.gitPrOpen = false;
    renderGitTask();
  });
  gitPrCreateBtn.addEventListener("click", createGitPr);
  gitCiBtn.addEventListener("click", loadGitCi);
  gitCiBox.addEventListener("click", function (event) {
    var btn = event.target.closest("[data-action='ci-send']");
    if (btn) {
      sendGitCiBack();
    }
  });

  reviewFiles.addEventListener("click", function (event) {
    var head = event.target.closest(".review-file-head");
    if (head) {
      var key = head.dataset.key;
      if (key) {
        state.reviewCollapsed[key] = !state.reviewCollapsed[key];
      }
      renderReview();
      return;
    }
    var num = event.target.closest(".diff-linenum");
    if (num) {
      state.reviewPendingNote = {
        file: num.dataset.file,
        line: Number(num.dataset.line),
        side: num.dataset.side
      };
      if (state.task) {
        state.reviewCollapsed[state.task.id + "|" + num.dataset.file] = false;
      }
      renderReview();
      var inputs = reviewFiles.querySelectorAll(".note-form-row .note-input");
      if (inputs.length) {
        inputs[inputs.length - 1].focus();
      }
      return;
    }
    var del = event.target.closest(".note-delete");
    if (del) {
      deleteReviewNote(del.dataset.noteId);
      return;
    }
    var submit = event.target.closest(".note-submit");
    if (submit) {
      submitReviewNote(submit);
      return;
    }
    var cancel = event.target.closest(".note-cancel");
    if (cancel) {
      state.reviewPendingNote = null;
      renderReview();
    }
  });

  reviewFiles.addEventListener("keydown", function (event) {
    if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
      var input = event.target.closest(".note-input");
      if (!input) {
        return;
      }
      event.preventDefault();
      var form = input.closest(".note-form-row");
      if (form) {
        var btn = form.querySelector(".note-submit");
        if (btn) {
          submitReviewNote(btn);
        }
      }
    }
  });

  taskOverviewList.addEventListener("click", function (event) {
    var actionEl = event.target.closest("[data-action]");
    var itemEl = event.target.closest(".task-overview-item");
    if (!itemEl) {
      return;
    }
    var tid = itemEl.dataset.id;
    if (!tid) {
      return;
    }
    if (actionEl) {
      var action = actionEl.dataset.action;
      if (action === "cancel") {
        cancelQueuedTask(tid);
        return;
      }
      if (action === "toggle") {
        // T44：点卡片正文 = 就地展开 / 折叠，不再替换下方当前任务面板
        toggleOverviewTask(tid);
        return;
      }
      if (action === "note") {
        startNoteEdit(tid);
        return;
      }
      if (action === "note-save") {
        saveTaskNote(tid);
        return;
      }
      if (action === "note-cancel") {
        cancelNoteEdit();
        return;
      }
      if (action === "delete") {
        openTaskDeleteConfirm(tid);
        return;
      }
      return;
    }
    // 点卡片正文区域也展开 / 折叠（输入框、详情区不触发）
    if (event.target.closest(".task-overview-main")) {
      toggleOverviewTask(tid);
    }
  });

  taskOverviewList.addEventListener("input", function (event) {
    var input = event.target.closest(".task-overview-note-input");
    if (!input) {
      return;
    }
    var itemEl = input.closest(".task-overview-item");
    var tid = itemEl ? itemEl.dataset.id : "";
    if (!tid) {
      return;
    }
    var cut = truncateTaskNote(input.value);
    if (cut.truncated) {
      input.value = cut.value;
      try {
        input.setSelectionRange(cut.value.length, cut.value.length);
      } catch (e) {
        /* 忽略不支持设置光标的输入框 */
      }
      toast("标注最多 " + TASK_NOTE_MAX_LEN + " 个字，已截断");
    }
    if (state.noteEditing && state.noteEditing.tid === tid) {
      state.noteEditing.value = input.value;
    }
  });

  taskOverviewList.addEventListener("keydown", function (event) {
    var input = event.target.closest(".task-overview-note-input");
    if (!input) {
      return;
    }
    var itemEl = input.closest(".task-overview-item");
    var tid = itemEl ? itemEl.dataset.id : "";
    if (!tid) {
      return;
    }
    if (event.key === "Enter" && !event.isComposing) {
      event.preventDefault();
      saveTaskNote(tid);
    } else if (event.key === "Escape") {
      event.preventDefault();
      cancelNoteEdit();
    }
  });

  if (taskDeleteConfirmOkBtn) {
    taskDeleteConfirmOkBtn.addEventListener("click", confirmTaskDelete);
  }
  if (taskDeleteConfirmCancelBtn) {
    taskDeleteConfirmCancelBtn.addEventListener("click", hideTaskDeleteConfirm);
  }

  stepList.addEventListener("click", function (event) {
    var head = event.target.closest(".step-head");
    var li = event.target.closest(".step");
    if (!head || !li) {
      return;
    }
    var key = li.dataset.stepKey;
    if (!key) {
      return;
    }
    var expanded = li.classList.toggle("is-expanded");
    state.expandedSteps[key] = expanded;
  });

  document.addEventListener("visibilitychange", function () {
    if (!document.hidden) {
      pollTick();
    }
  });

  searchInput.addEventListener("input", renderSessions);

  composer.addEventListener("submit", function (event) {
    event.preventDefault();
    sendMessage();
  });

  messageInput.addEventListener("input", function () {
    autoResize();
    updateMentionPopover();
  });
  messageInput.addEventListener("keydown", function (event) {
    var mentionOpen = state.groupMention.open && state.groupMention.items.length > 0;
    if (mentionOpen) {
      if (event.key === "ArrowDown") {
        event.preventDefault();
        moveMentionActive(1);
        return;
      }
      if (event.key === "ArrowUp") {
        event.preventDefault();
        moveMentionActive(-1);
        return;
      }
      if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
        event.preventDefault();
        selectMention(state.groupMention.activeIndex);
        return;
      }
      if (event.key === "Tab" && !event.isComposing) {
        event.preventDefault();
        selectMention(state.groupMention.activeIndex);
        return;
      }
      if (event.key === "Escape") {
        event.preventDefault();
        closeMentionPopover();
        return;
      }
    }
    if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      sendMessage();
    }
  });

  attachBtn.addEventListener("click", function () {
    fileInput.click();
  });

  fileInput.addEventListener("change", function () {
    uploadFiles(fileInput.files);
    fileInput.value = "";
  });

  pendingFiles.addEventListener("click", function (event) {
    var btn = event.target.closest(".pending-remove");
    if (!btn) {
      return;
    }
    var index = Number(btn.dataset.index);
    if (!isNaN(index) && index >= 0 && index < state.pending.length) {
      state.pending.splice(index, 1);
      renderPending();
    }
  });

  // 拖拽文件到聊天区上传
  function hasFiles(event) {
    if (!event.dataTransfer) {
      return false;
    }
    if (event.dataTransfer.files && event.dataTransfer.files.length) {
      return true;
    }
    var types = event.dataTransfer.types || [];
    for (var i = 0; i < types.length; i += 1) {
      if (types[i] === "Files") {
        return true;
      }
    }
    return false;
  }

  panelChat.addEventListener("dragenter", function (event) {
    if (hasFiles(event)) {
      event.preventDefault();
      panelChat.classList.add("is-dragover");
    }
  });
  panelChat.addEventListener("dragover", function (event) {
    if (hasFiles(event)) {
      event.preventDefault();
      event.dataTransfer.dropEffect = "copy";
      panelChat.classList.add("is-dragover");
    }
  });
  panelChat.addEventListener("dragleave", function (event) {
    if (!event.relatedTarget || !panelChat.contains(event.relatedTarget)) {
      panelChat.classList.remove("is-dragover");
    }
  });
  panelChat.addEventListener("drop", function (event) {
    if (!hasFiles(event)) {
      return;
    }
    event.preventDefault();
    panelChat.classList.remove("is-dragover");
    if (event.dataTransfer && event.dataTransfer.files) {
      uploadFiles(event.dataTransfer.files);
    }
  });
  // 防止文件拖到页面其他位置时浏览器直接打开文件
  document.addEventListener("dragover", function (event) {
    if (hasFiles(event)) {
      event.preventDefault();
    }
  });
  document.addEventListener("drop", function (event) {
    if (hasFiles(event)) {
      event.preventDefault();
      panelChat.classList.remove("is-dragover");
    }
  });

  tabbar.addEventListener("click", function (event) {
    var btn = event.target.closest(".tab-btn");
    if (btn) {
      setView(btn.dataset.view);
    }
  });

  // ---------- 健康检查与启动 ----------

  function checkHealth() {
    if (typeof window.fetch !== "function") {
      return;
    }
    window.fetch("/api/health")
      .then(function (res) {
        if (!res.ok) {
          throw new Error("bad status");
        }
        return res.json();
      })
      .then(function (data) {
        if (data && data.version) {
          versionText.textContent = "v" + data.version;
        }
        serviceText.textContent = "本地服务在线";
      })
      .catch(function () {
        serviceChip.classList.add("is-offline");
        serviceText.textContent = "本地服务离线";
      });
  }

  function currentTheme() {
    return document.documentElement.dataset.theme === "light" ? "light" : "dark";
  }

  function syncThemeButton(theme) {
    if (themeToggleBtn) {
      themeToggleBtn.textContent = theme === "light" ? "🌙 暗色" : "☀ 亮色";
      themeToggleBtn.title = "切换亮色 / 暗色界面";
    }
    if (themeSettingsBtn) {
      themeSettingsBtn.textContent = theme === "light" ? "切换为暗色" : "切换为亮色";
    }
    if (themeState) {
      themeState.textContent = theme === "light" ? "亮色" : "暗色";
    }
  }

  function applyTheme(theme, persist) {
    var next = theme === "light" ? "light" : "dark";
    if (next === "light") {
      document.documentElement.dataset.theme = "light";
    } else {
      delete document.documentElement.dataset.theme;
    }
    if (persist) {
      try {
        window.localStorage.setItem(THEME_STORAGE_KEY, next);
      } catch (e) {
        /* 隐私模式下 localStorage 不可用，忽略即可 */
      }
    }
    syncThemeButton(next);
  }

  function toggleTheme() {
    var next = currentTheme() === "light" ? "dark" : "light";
    applyTheme(next, true);
    toast(next === "light" ? "已切换为亮色界面" : "已切换为暗色界面");
  }

  function initTheme() {
    var saved = null;
    try {
      saved = window.localStorage.getItem(THEME_STORAGE_KEY);
    } catch (e) {
      /* 隐私模式下 localStorage 不可用，按默认暗色显示 */
    }
    applyTheme(saved === "light" ? "light" : "dark", false);
  }

  function boot() {
    initTheme();
    initAutoSpeakSetting();
    initAgentColorPicker();
    initAgentHotkeyInput();
    // T46：快捷键触发用捕获阶段监听，命中智能体快捷键时先拦住其它快捷键和浏览器默认行为
    document.addEventListener("keydown", agentHotkeyKeydown, true);
    loadDesktopPrefs();
    loadSessionAgents();
    renderAll();
    mapBindEvents();
    filesBindEvents();
    convertBindEvents();
    understandBindEvents();
    pluginsBindEvents();
    browserBindEvents();
    automationBindEvents();
    desktop2BindEvents();
    bindWizardEvents();
    bindAboutEvents();
    setView("chat");
    loadWizardState();
    loadAbout();
    loadDesktopMeta();
    if (state.split.enabled) {
      applySplitLayout();
    } else {
      splitSyncButton();
    }
    autoResize();
    checkHealth();
    loadVoiceSetting();
    loadTaskOverview();
    loadAgents();
    loadMcpServers();
    loadSessions()
      .then(function (id) {
        if (id) {
          loadSessionTasks(id);
          return loadMessages(id);
        }
        return null;
      })
      .catch(function (err) {
        toast("加载会话失败：" + (err && err.message ? err.message : "网络错误"));
      });
    window.setInterval(pollTick, 1000);
  }

  boot();
})();
