"""任务与调度器之间的约定。"""

# 仅图片下载遇 CDN 验证页且没有其他错误时，使用此码标明失败原因。
IMAGE_CDN_CHALLENGE = 75

# 脚本主动报告中断、POSIX SIGINT、Windows STATUS_CONTROL_C_EXIT。
INTERRUPTED = {130, -2, 0xC000013A}

# 父进程为每次正式执行单独分配；不从 stdout/stderr 提取公开信息。
ERROR_FILE = "WIKI_BOT_ERROR_FILE"
