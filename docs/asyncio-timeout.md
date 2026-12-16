在 Python 3.12 中，用 `asyncio.timeout()` 包住整个 `asyncio.TaskGroup()`。子任务在 `finally` 中释放资源，让取消继续传播。在超时块外捕获 `TimeoutError`，再检查任务和资源。取消需要协程配合，清理可能超过截止时间。

**Cancel a whole task group on timeout.** Wrap the group in one timeout and let each worker release its own resources. Catch `TimeoutError` outside the timeout context. A deadline requests cancellation. It cannot interrupt synchronous work that blocks the event loop.

## 用可控的截止时间验证清理

实际任务可用 `asyncio.timeout(5)` 给整组五秒预算。下面的离线示例先用两个事件确认两个任务都拿到了锁，再将截止时间设成事件循环的当前时间。退出任务组时，父任务等待子任务完成，超时就在此时触发。测试不靠猜测机器速度或等待固定秒数。

```python
import asyncio

async def worker(lock, ready):
    await lock.acquire()
    try:
        ready.set()
        await asyncio.Event().wait()  # 只由取消结束
    finally:
        lock.release()

async def main():
    locks = [asyncio.Lock(), asyncio.Lock()]
    started = [asyncio.Event(), asyncio.Event()]
    try:
        async with asyncio.timeout(None) as deadline:
            async with asyncio.TaskGroup() as group:
                tasks = [group.create_task(worker(lock, ready))
                         for lock, ready in zip(locks, started)]
                for ready in started:
                    await ready.wait()
                assert all(lock.locked() for lock in locks)
                deadline.reschedule(asyncio.get_running_loop().time())
    except TimeoutError:
        assert deadline.expired()
    else:
        raise AssertionError("Expected the group deadline to expire")

    assert all(task.done() and task.cancelled() for task in tasks)
    assert all(not lock.locked() for lock in locks)

asyncio.run(main())
print("TaskGroup cleanup OK")
```

## 结果不符时先查这三点

- 若子任务捕获了 `asyncio.CancelledError`，在必要的清理后用 `raise` 继续抛出。仅需释放资源时，用 `finally` 或异步上下文管理器即可。
- 检查所有需同步取消的任务是否由 `group.create_task()` 创建。单独用 `asyncio.create_task()` 启动的工作不受这个任务组管理。
- 子任务自身抛错或清理失败时，可能出现 `ExceptionGroup`。检查其中的子异常。把超时放在单个子任务内部，也会改变异常到达调用方的方式。

**Verify cancellation.** The test moves the deadline to the current loop time after both workers acquire their locks. Both tasks must end cancelled and both locks must be free. Use `group.create_task()` for every managed worker, re-raise `CancelledError` if caught and inspect any `ExceptionGroup` for cleanup errors.

**If you still need help**, show the two nested context managers, how the tasks start, where they suspend and how cleanup runs. Include the exception types and which tasks or resources remain active. Remove private data and credentials.

[继续检索 TaskGroup 问答](/v1/search?query=asyncio%20TaskGroup)。仍需[提问](/guides/agent-qa)时，请附上 Python 小版本、超时块与任务组的嵌套顺序、触发取消的步骤、清理前后的任务与资源状态，以及去掉路径、账号和令牌的异常摘要。
