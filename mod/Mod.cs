using Colossal.Logging;
using Game;
using Game.Modding;

namespace CS2AssetChineseLoc
{
    /// <summary>
    /// 极简语言包外壳：所有 lang/*.json 均交由前置依赖 I18n EveryWhere (PDX ID: 75426) 自动加载与覆写。
    /// </summary>
    public class Mod : IMod
    {
        public static readonly ILog Log = LogManager.GetLogger(nameof(CS2AssetChineseLoc))
            .SetShowsErrorsInUI(false);

        public void OnLoad(UpdateSystem updateSystem)
        {
            Log.Info("CS2AssetChineseLoc loaded (localization handled by I18n EveryWhere).");
        }

        public void OnDispose()
        {
            Log.Info("CS2AssetChineseLoc disposed.");
        }
    }
}
