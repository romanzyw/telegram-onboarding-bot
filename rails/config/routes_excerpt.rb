# Add to config/routes.rb (inside Rails.application.routes.draw do ... end)

namespace :registrations do
  resources :couriers, only: [:new, :create] do
    get :success, on: :member
  end
end

namespace :api do
  namespace :make do
    get   "couriers/by_token/:token", to: "couriers#show"
    patch "couriers/by_token/:token", to: "couriers#update"
  end
end
