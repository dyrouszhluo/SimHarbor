import { UIAbility } from '@kit.AbilityKit';
import { window } from '@kit.ArkUI';

export default class EntryAbility extends UIAbility {
  async onWindowStageCreate(stage: window.WindowStage): Promise<void> {
    try {
      const main = stage.getMainWindowSync();
      await main.setWindowLayoutFullScreen(true);
      await main.setWindowSystemBarEnable([]);
      await main.setSpecificSystemBarEnabled('navigationIndicator', false);
    } catch {
      // Some window modes reserve system bars. Keep the lab usable there.
    }
    stage.loadContent('pages/Index');
  }
}
