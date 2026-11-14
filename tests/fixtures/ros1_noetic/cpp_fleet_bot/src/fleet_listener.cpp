#include <ros/ros.h>
#include <tf/transform_listener.h>
#include <geometry_msgs/PoseStamped.h>
#include <std_msgs/String.h>

#include <string>

#include <cpp_fleet_bot/Dispatch.h>
#include <cpp_fleet_bot/RobotStatus.h>

class FleetListener {
public:
  FleetListener() : private_nh_("~"), tf_listener_() {
    private_nh_.param<std::string>("robot_id", robot_id_, "robot_1");
    private_nh_.param<std::string>("map_frame", map_frame_, "map");
    private_nh_.param<std::string>("odom_frame", odom_frame_, "odom");
    private_nh_.param<std::string>("base_frame", base_frame_, "base_link");
    status_pub_ = nh_.advertise<cpp_fleet_bot::RobotStatus>("cpp_status", 10, true);
    debug_pub_ = nh_.advertise<std_msgs::String>("debug", 5);
    goal_sub_ = nh_.subscribe("navigation_goal", 3, &FleetListener::goalCallback, this);
    dispatch_service_ = nh_.advertiseService("cpp_dispatch", &FleetListener::dispatchCallback, this);
  }

  void publishStatus() {
    cpp_fleet_bot::RobotStatus status;
    status.robot_id = robot_id_;
    status.frame_id = base_frame_;
    status.battery_percent = 87.5;
    status.available = true;
    status_pub_.publish(status);
  }

private:
  void goalCallback(const geometry_msgs::PoseStamped::ConstPtr& goal) {
    tf::StampedTransform transform;
    try {
      tf_listener_.lookupTransform(map_frame_, base_frame_, goal->header.stamp, transform);
    } catch (tf::TransformException& error) {
      ROS_WARN("Transform unavailable: %s", error.what());
    }
  }

  bool dispatchCallback(cpp_fleet_bot::Dispatch::Request& request,
                        cpp_fleet_bot::Dispatch::Response& response) {
    ROS_INFO("Dispatching %s to %s", request.mission_id.c_str(), robot_id_.c_str());
    response.accepted = true;
    response.detail = "accepted";
    return true;
  }

  ros::NodeHandle nh_;
  ros::NodeHandle private_nh_;
  tf::TransformListener tf_listener_;
  ros::Publisher status_pub_;
  ros::Publisher debug_pub_;
  ros::Subscriber goal_sub_;
  ros::ServiceServer dispatch_service_;
  std::string robot_id_;
  std::string map_frame_;
  std::string odom_frame_;
  std::string base_frame_;
};

int main(int argc, char** argv) {
  ros::init(argc, argv, "fleet_listener");
  FleetListener listener;
  ros::spin();
  return 0;
}
