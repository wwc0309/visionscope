"""在PyCharm直接运行的本地训练与配对评测入口。

模型与Python依赖由操作人员提前准备。本入口只读本地模型，不下载、
安装软件或启动网页；实验产物保存在项目var/runs/experiments目录。
"""

from pathlib import Path
import sys
import logging

# formal使用仓库内冻结数据与8B配置。
PROFILE = 'formal'
EXPERIMENT_NAME = 'run1'
# 首次正式实验先执行两步短跑；同一实验已有兼容的成功记录时复用。
RUN_PROBE = True
# 根据通过准入的训练样本数和梯度累积计算优化器步数。
TRAINING_EPOCHS = 2.0
# 训练结束后执行最终测试；训练过程只用开发集选择最佳适配器。
EVALUATE_TEST = True


def main() -> int:
    """读取本文件的实验选项，执行已有管线并返回进程退出码。"""
    root = Path(__file__).resolve().parent
    sys.path.insert(0, str(root / 'src'))
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(message)s', datefmt='%H:%M:%S')
    from training.experiment import ExperimentSettings, run_experiment
    try:
        result = run_experiment(ExperimentSettings(
            profile=PROFILE, name=EXPERIMENT_NAME, run_probe=RUN_PROBE,
            evaluate_test=EVALUATE_TEST, training_epochs=TRAINING_EPOCHS,
        ), root=root)
    except KeyboardInterrupt:
        print('\n运行已停止；已提交检查点保留，再次运行可尝试恢复。', flush=True)
        return 130
    except Exception as error:
        logging.exception('实验运行未完成')
        print(f'\n运行未完成：{error}\n已创建实验目录时，完整错误同时保存在error.txt。', flush=True)
        return 1
    print(f"\n训练与评测完成。回传整个目录：{result['output']}", flush=True)
    print(f"开发集问答报告：{result['answers']}", flush=True)
    if result['test_answers']:
        print(f"测试集问答报告：{result['test_answers']}", flush=True)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
