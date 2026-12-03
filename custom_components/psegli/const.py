"""Constants for the PSEG Long Island integration."""

DOMAIN = "psegli"

# Defaults
DEFAULT_NAME = "PSEG Long Island"
DEFAULT_SCAN_INTERVAL = 300  # 5 minutes

# Configuration
CONF_COOKIE = "cookie"
CONF_USERNAME = "username"
CONF_PASSWORD = "password"
CONF_MFA_METHOD = "mfa_method"  # "email" or "sms"
CONF_OFF_PEAK_RATE = "off_peak_rate"
CONF_ON_PEAK_RATE = "on_peak_rate"
DEFAULT_OFF_PEAK_RATE = 0.25  # $/kWh (PSEG LI Rate 194 all-in Off-Peak rate)
DEFAULT_ON_PEAK_RATE = 0.42   # $/kWh (PSEG LI Rate 194 all-in On-Peak rate)
DAILY_SERVICE_CHARGE = 0.56    # $/day (PSEG LI Rate 194 basic service charge)

# Addon configuration
CONF_ADDON_URL = "addon_url"
DEFAULT_ADDON_URL = "http://localhost:8000"

# Sensor names
SENSOR_TOTAL_ENERGY = "total_energy"
SENSOR_DAILY_USAGE = "daily_usage"
SENSOR_WEEKLY_USAGE = "weekly_usage"
SENSOR_CURRENT_USAGE = "current_usage"
SENSOR_OFF_PEAK_USAGE = "off_peak_usage"
SENSOR_ON_PEAK_USAGE = "on_peak_usage"
SENSOR_TEMPERATURE = "temperature"

# Sensor attributes
ATTR_LAST_UPDATE = "last_update"
ATTR_COMPARISON = "comparison"
ATTR_DESCRIPTION = "description" 