# Chạy trên Kaggle (ổn định hơn Colab)

| | Colab miễn phí | Kaggle miễn phí |
|---|---|---|
| GPU | T4, giới hạn không báo trước | T4 x2, **30 giờ/tuần** (xem ở trang Settings) |
| Tắt trình duyệt | dừng sau ít phút | **vẫn chạy** (chế độ Save & Run All) |
| Thời gian tối đa 1 phiên | ~1–12 giờ, hay ngắt | ~12 giờ (notebook tự dừng ở 11,5 giờ) |
| Lưu lịch sử | Google Drive | mục Output của phiên chạy |

## Cài một lần

1. Đăng ký / đăng nhập **kaggle.com**. Vào **Settings → Phone verification**, xác minh số điện thoại (bắt buộc để bật Internet và GPU).
2. Mở link này để chép notebook về tài khoản của bạn:
   https://www.kaggle.com/kernels/welcome?src=https://github.com/hanhnth2/video-tieng-viet/blob/main/kaggle_run_web.ipynb
3. Cột bên phải **Session options** (hoặc biểu tượng ⚙): **Accelerator → GPU T4 x2**, **Internet → On**. Bấm **Save** / đổi tên notebook nếu muốn.
4. Menu **Add-ons → Secrets → Add Secret**, thêm từng khoá (giá trị giống trong Colab), rồi **tick ô Attached** bên cạnh mỗi khoá:
   - `GATEWAY_URL`, `GATEWAY_TOKEN` (**bắt buộc**: chạy nền không xem được link tạm, phải dùng link cố định)
   - `GEMINI_API_KEY`, `PIXABAY_API_KEY`, `XHS_COOKIE`, `APP_PASSWORD`… (cái nào có thì thêm)

## Mỗi lần dùng

1. Mở notebook trên Kaggle → **Save Version** (góc trên phải) → chọn **Save & Run All (Commit)** → **Save**.
2. Đợi 5–7 phút (cài đặt), mở link cố định `https://video-tieng-viet.<tài-khoản>.workers.dev` trên máy tính hoặc app Android.
3. Bạn có thể **tắt trình duyệt, tắt máy tính**: Kaggle vẫn chạy tối đa 11,5 giờ.
4. Xong việc thì dừng để tiết kiệm giờ GPU: trang Kaggle → biểu tượng **View Active Events** (góc dưới trái) → ⋯ → **Stop session**.

Mã nguồn luôn tự lấy bản mới nhất từ GitHub, **không cần chép lại notebook** khi phần mềm được cập nhật.

## Lưu ý
- Video làm xong nên **tải về ngay**. Sau khi phiên kết thúc, video vẫn còn trong mục **Output** của lần chạy đó (trang notebook → tab Output → `data/jobs/<mã>/result.mp4`), nhưng phiên mới bắt đầu với lịch sử trống.
- Xem nhật ký khi cần gỡ lỗi: View Active Events → bấm vào phiên đang chạy → **Logs**.
- Hết 30 giờ GPU/tuần: chuyển sang Colab, hoặc đợi Kaggle cấp lại giờ tuần mới (ngày cấp lại ghi ở trang Settings → Quota của Kaggle).
