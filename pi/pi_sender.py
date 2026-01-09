import time
import requests

import board
import busio
import adafruit_ahtx0
import adafruit_bmp280
import spidev

VM_URL = "http://172.22.249.230:5000/api/ingest"
INTERVAL_S = 2

# ---------- MCP3008 (MQ135 via ADC) ----------
SPI_BUS = 0
SPI_DEVICE = 0
MQ135_CH = 0
VREF = 3.3

spi = spidev.SpiDev()
spi.open(SPI_BUS, SPI_DEVICE)
spi.max_speed_hz = 1_000_000


def read_mcp3008(ch: int) -> int:
    if not 0 <= ch <= 7:
        raise ValueError("MCP3008 channel must be 0..7")

    r = spi.xfer2([1, (8 + ch) << 4, 0])
    return ((r[1] & 3) << 8) | r[2]


def adc_to_volts(adc: int) -> float:
    return (adc / 1023.0) * VREF


# ---------- AHT20 + BMP280 over I2C ----------
i2c = busio.I2C(board.SCL, board.SDA)
aht = adafruit_ahtx0.AHTx0(i2c)
bmp = adafruit_bmp280.Adafruit_BMP280_I2C(i2c)


def estimate_eco2_from_mq135(volts: float) -> float:
    """
    Rough eCO2 estimate (NOT calibrated).
    0.4V ≈ 400 ppm
    2.0V ≈ 2000 ppm
    """
    v = max(0.4, min(2.0, volts))
    return 400 + (v - 0.4) * 1000


def estimate_iaq_from_eco2(eco2: float) -> int:
    if eco2 < 800:
        return 50
    if eco2 < 1200:
        return 100
    if eco2 < 1600:
        return 150
    if eco2 < 2000:
        return 200
    return 300


def main():
    print("Starting sensor loop. Press Ctrl+C to stop.")
    try:
        while True:
            temp_c = float(aht.temperature)
            hum_pct = float(aht.relative_humidity)
            pres_hpa = float(bmp.pressure)

            adc = read_mcp3008(MQ135_CH)
            mq_volt = adc_to_volts(adc)

            eco2_ppm = estimate_eco2_from_mq135(mq_volt)
            iaq_index = estimate_iaq_from_eco2(eco2_ppm)

            payload = {
                "ts": time.time(),
                "aht_temp_c": round(temp_c, 2),
                "humidity_pct": round(hum_pct, 1),
                "pressure_hpa": round(pres_hpa, 1),
                "mq_volt": round(mq_volt, 3),
                "eco2_ppm": round(eco2_ppm),
                "iaq_index": iaq_index,
            }

            try:
                r = requests.post(VM_URL, json=payload, timeout=5)
                print("PUSH", r.status_code, payload)
            except requests.exceptions.RequestException as e:
                print("NET ERROR:", e)

            time.sleep(INTERVAL_S)

    except KeyboardInterrupt:
        print("\nStopping gracefully...")

    finally:
        spi.close()
        print("SPI closed. Bye 👋")



if __name__ == "__main__":
    main()
