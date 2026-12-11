//! The four original Boosty modes, separate from automatic submit admission.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum AccessMode {
    Public,
    Subscribers,
    SubscribersOrOnce,
    Once,
}

impl AccessMode {
    pub fn from_storage(value: &str) -> Result<Self, &'static str> {
        match value {
            "public" => Ok(Self::Public),
            "subscribers" => Ok(Self::Subscribers),
            "subscribers_or_once" => Ok(Self::SubscribersOrOnce),
            "once" => Ok(Self::Once),
            _ => Err("unknown Boosty access mode"),
        }
    }

    pub fn storage_key(self) -> &'static str {
        match self {
            Self::Public => "public",
            Self::Subscribers => "subscribers",
            Self::SubscribersOrOnce => "subscribers_or_once",
            Self::Once => "once",
        }
    }

    pub fn label(self) -> &'static str {
        match self {
            Self::Public => "Открыт для всех",
            Self::Subscribers => "Только подписчики",
            Self::SubscribersOrOnce => "Подписчики или разовая оплата",
            Self::Once => "Только разовая оплата",
        }
    }

    pub fn from_label(value: &str) -> Result<Self, &'static str> {
        [
            Self::Public,
            Self::Subscribers,
            Self::SubscribersOrOnce,
            Self::Once,
        ]
        .into_iter()
        .find(|mode| mode.label() == value)
        .ok_or("Boosty access mode not confirmed")
    }

    pub fn requires_subscription(self) -> bool {
        matches!(self, Self::Subscribers | Self::SubscribersOrOnce)
    }

    pub fn requires_one_time_price(self) -> bool {
        matches!(self, Self::SubscribersOrOnce | Self::Once)
    }

    /// The frozen SQLite plan has no one-time price/currency contract.
    /// Never assume the site's default price or silently downgrade access.
    pub fn validate_automatic(self, level: Option<i64>) -> Result<(), &'static str> {
        if self.requires_one_time_price() {
            return Err(
                "Boosty one-time access requires an explicit verified price; use manual publishing",
            );
        }
        match (self, level) {
            (Self::Public, None) => Ok(()),
            (Self::Subscribers, Some(id)) if id > 0 => Ok(()),
            (Self::Public, _) => Err("public Boosty post must not specify a subscription level"),
            _ => Err("Boosty subscription access requires a positive level ID"),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::AccessMode;

    #[test]
    fn original_modes_round_trip_exactly_without_aliases() {
        for (key, label, subscription, price) in [
            ("public", "Открыт для всех", false, false),
            ("subscribers", "Только подписчики", true, false),
            (
                "subscribers_or_once",
                "Подписчики или разовая оплата",
                true,
                true,
            ),
            ("once", "Только разовая оплата", false, true),
        ] {
            let mode = AccessMode::from_storage(key).unwrap();
            assert_eq!(mode.storage_key(), key);
            assert_eq!(mode.label(), label);
            assert_eq!(AccessMode::from_label(label).unwrap(), mode);
            assert_eq!(mode.requires_subscription(), subscription);
            assert_eq!(mode.requires_one_time_price(), price);
        }
        assert!(AccessMode::from_storage("").is_err());
        assert!(AccessMode::from_storage("PUBLIC").is_err());
        assert!(AccessMode::from_label("Только подписчики и другие").is_err());
    }

    #[test]
    fn automated_submission_never_invents_a_one_time_price_or_level() {
        for level in [None, Some(-1), Some(0), Some(1)] {
            assert!(AccessMode::Once.validate_automatic(level).is_err());
            assert!(AccessMode::SubscribersOrOnce
                .validate_automatic(level)
                .is_err());
        }
        assert!(AccessMode::Public.validate_automatic(None).is_ok());
        assert!(AccessMode::Public.validate_automatic(Some(1)).is_err());
        assert!(AccessMode::Subscribers.validate_automatic(Some(1)).is_ok());
        for level in [None, Some(0), Some(-1)] {
            assert!(AccessMode::Subscribers.validate_automatic(level).is_err());
        }
    }
}
