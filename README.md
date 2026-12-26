# Sai vặt

**Skill** giúp ứng dụng bạn đang mở (Claude Code, ChatGPT/Codex hoặc Antigravity) làm trợ lý chính và giao một phần việc cho trợ lý AI có chi phí thấp hơn. Trợ lý chính vẫn kiểm tra kết quả và trả lời bạn. Khi Codex hoặc Antigravity làm chính, skill ưu tiên nhà cung cấp còn lại để giữ hạn mức chính (Antigravity vẫn dùng `agy` nhẹ cho việc `easy`).

**Popup** là chú cua nhỏ bám theo cửa sổ Claude, ChatGPT hoặc Antigravity trên Windows. Bấm vào cua để xem hạn mức còn lại của từng tài khoản ChatGPT và Gemini trong Antigravity.

## Cài trong 3 bước

1. Chuẩn bị Windows, Python 3.10+ có lệnh `python` và ít nhất một CLI đã đăng nhập (`codex` hoặc `agy`). Với worker `gpt`, bắt buộc cài Codex CLI độc lập qua npm (`npm install -g @openai/codex@latest`) và có trên `PATH` (không dùng bản đi kèm VS Code hay ứng dụng desktop). Để dùng popup, cần thêm ứng dụng Claude, ChatGPT hoặc Antigravity trên máy, Tkinter và Pillow (`python -m pip install Pillow` nếu thiếu).
2. Tải ZIP, giải nén vào thư mục bạn có quyền ghi và muốn giữ lâu dài. Mở PowerShell tại đó.
3. Chạy `powershell -NoProfile -ExecutionPolicy Bypass -File .\install.ps1`. Thêm `-NoPopup` nếu chỉ cần skill, hoặc `-Yes` để ghi đè thư mục skill cũ không cần hỏi. Mở lại Claude Code, Codex hoặc Antigravity để nhận skill.

Trình cài đặt skill cho `~/.claude/skills`, `~/.codex/skills` và `~/.gemini/config/skills` (hỏi trước khi thay trừ khi có `-Yes`), đồng thời mở cua ngay và tạo một lối tắt chung trong Startup cho cả ba ứng dụng. Nếu thiếu điều kiện chạy popup và bạn không truyền `-Popup`, trình cài chỉ cảnh báo và vẫn cài skill. Trình cài không cần quyền quản trị và không tải thêm gì.

Khi cài cho Codex, trình cài tạo `~/.codex/rules/sai-vat.rules` để cho phép Python chạy riêng bản `delegate.py` đã cài bên ngoài sandbox của Codex.
Thêm `-NoCodexRule` để bỏ qua bước tạo rule. Với bản Codex, hãy tự chạy các lệnh kiểm tra sau khi worker hoàn tất.

## Dùng thử

- Nhắn “Sai vặt, nhờ trợ lý đọc thư mục này và tóm tắt cách chạy thử. Không sửa tệp.” Chỉ giao nội dung bạn được phép chia sẻ.
- Mở Claude, ChatGPT hoặc Antigravity. Cua đi theo cửa sổ bạn đang dùng và ẩn khi các ứng dụng đóng hoặc thu nhỏ. Kéo cua để đổi chỗ riêng cho từng ứng dụng.
- Bấm cua rồi bấm một vòng để xem phần trăm và giờ đặt lại. Nửa trên là 5 giờ, nửa dưới là tuần. Bấm chuột phải vào cua để cập nhật hoặc tắt. Muốn mở lại, chạy `pythonw .\popup\quota-popup.pyw`.

![Cua cạnh nút chọn mô hình trong Antigravity](docs/popup-agy.png)
*Cua cạnh nút chọn mô hình trong Antigravity.*

![Cua trên cửa sổ Claude](docs/popup-claude.png)
*Cua trên cửa sổ Claude.*

## Khóa mô hình và nhiều tài khoản Codex (`~/.sai-vat/config.json`)

Bạn có thể tự tạo tệp tùy chọn `~/.sai-vat/config.json` (trình cài không bao giờ tự tạo hay sửa tệp này) để khóa danh sách mô hình và mức `effort` mà worker được phép chạy:

```json
{
  "levels": {
    "easy": [["agy", "gemini-4-neon-high", null], ["gpt", "gpt-6.3-astra", "high"]],
    "normal": [["agy", "gemini-4-neon-high", null], ["gpt", "gpt-6.3-astra", "high"]],
    "hard": [["gpt", "gpt-6.3-astra", "high"], ["agy", "gemini-4-carbon-high", null]],
    "design": [["gpt", "gpt-6.3-astra", "high"]],
    "review": [["gpt", "gpt-6.3-astra", "high"], ["agy", "gemini-4-carbon-high", null]]
  },
  "codex_homes": ["~/.codex-nick2", "~/.codex-nick3"]
}
```

- Khi có tệp này, `levels` thay thế hoàn toàn danh sách mặc định; mọi `--model`, `--effort` hoặc `--continue` ngoài danh sách đều bị từ chối. Nếu tệp hỏng hoặc sai định dạng, script dừng ngay và không quay về mặc định.
- `codex_homes` (tùy chọn) thử lần lượt các hồ sơ Codex đủ hạn mức, chỉ cho chạy tối đa một worker `gpt` cùng lúc trên máy và lưu lại hồ sơ đã dùng cho `--continue`.
- Lệnh `check` hiện hạn mức từng hồ sơ, liệt kê mô hình hiện có và báo `NEW MODELS` khi xuất hiện mô hình mới (dùng `check --ack` để ghi nhận vào `~/.sai-vat/known-models.json`).

## Chọn cửa sổ và thêm tài khoản

Lần đầu chạy, popup tìm thư mục `~/.codex` và lệnh `agy`, rồi tạo `popup/accounts.json` trên máy. Nếu chưa có tài khoản, hãy đăng nhập CLI trước rồi thêm mục theo mẫu [accounts.example.json](popup/accounts.example.json).

- Đặt `attach` là `both` (mặc định, gồm cả ba ứng dụng), `claude`, `chatgpt` hoặc `agy`.
- Thêm một dòng trong danh sách `accounts` cho mỗi hồ sơ đã đăng nhập. Đặt `name` tùy ý. Với `gpt`, `home` là thư mục Codex, ví dụ `~/.codex`. Với `agy`, để trống cho hồ sơ mặc định hoặc ghi thư mục người dùng của hồ sơ riêng.
- Chỉ điền đường dẫn, đừng dán thông tin đăng nhập. Tắt rồi mở lại cua để áp dụng.
- Để bỏ một tài khoản, mở thẻ chi tiết rồi bấm **Xóa** và xác nhận; thao tác chỉ gỡ mục khỏi `popup/accounts.json`, không đăng xuất hay xóa thư mục đăng nhập.

## Dữ liệu và kết nối

Popup đọc cấu hình, vị trí cua và kết quả từ CLI. Mỗi 10 phút, nó nhờ CLI kiểm tra đăng nhập và hỏi hạn mức qua `codex app-server` (`account/rateLimits/read`, `account/read`) hoặc `agy usage`. Email gần nhất của từng tài khoản được lưu cục bộ trong `popup/settings.json` (tệp bị bỏ qua khỏi Git) để vẫn hiện khi bị đăng xuất. Chính CLI dùng thông tin đăng nhập lưu trên máy. Nếu bạn bấm đăng nhập, popup mở lệnh đăng nhập của CLI tương ứng.

Mã trong kho không kết nối trực tiếp đến máy chủ nào và không tự gửi tệp đăng nhập đi đâu. CLI quyết định các máy chủ sẽ liên hệ. Chỉ xem mã ở đây thì không thể xác nhận danh sách tên miền hay lưu lượng khác của CLI.

Khi giao việc, CLI gửi yêu cầu và nội dung cần xử lý cho nhà cung cấp AI. Skill lưu nhật ký, thay đổi và bản sao cục bộ cho tác vụ ghi trong `delegate-runs` bên dưới `~/.claude`, `~/.codex` hoặc `~/.gemini/config`. Trước khi chạy, script cảnh báo nếu trong thư mục có tệp bí mật vì trợ lý có thể đọc chúng; bản sao tạm của tệp bí mật không đổi sẽ bị xóa khi kết thúc, còn bản cũ của tệp bí mật bị sửa hoặc xóa sẽ ở lại thư mục chạy đến đợt dọn sau 14 ngày. Tránh giao thư mục chứa bí mật hoặc dữ liệu khách hàng.

## Gỡ

Chạy `powershell -NoProfile -ExecutionPolicy Bypass -File .\uninstall.ps1` tại thư mục đã giải nén. Trình gỡ bỏ lối tắt và skill đã cài, khôi phục bản cũ nếu có và giữ lại các tệp bạn đã sửa. Cấu hình popup và nhật ký làm việc vẫn ở trên máy.

## English summary

Delegate tasks from Claude Code, ChatGPT/Codex or Antigravity to a lower-cost `agy` or Codex worker (the standalone npm `@openai/codex` CLI on `PATH` is required for `gpt` workers). Optional `~/.sai-vat/config.json` locks allowed worker models/efforts and can list multiple `codex_homes`. Run `install.ps1` to install the skill for all three apps and the Windows quota mascot with Startup auto-start (`-NoPopup` to skip the popup, `-Yes` to replace existing skills without prompting), or `uninstall.ps1` to remove them.

Not affiliated with OpenAI, Anthropic or Google.
